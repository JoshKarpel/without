# without-web

An opinionated HTTP and WebSocket router
for [`without-asgi`](../without-asgi/index.md).

`without-asgi` ships no router.
It parses scopes and events,
and it supplies tools for composing handlers
(`Middleware`, `stack`, `wrap`, and `buffered`).
`without-web` adds what `without-asgi` leaves to the application:

- path patterns with typed parameters, and 405 responses distinct from 404s;
- typed extraction of the query, headers, and body;
- mounting, scoped middleware, and exception handlers;
- reverse routing (`url_for`) and OpenAPI.

The [`without_web` API reference](reference.md) lists everything it exports.

The two packages meet at one type.
`Router.dispatch` has the type `HttpRouter[T]`,
which is what `make_asgi_app(http=...)` accepts.
You can pass a different router of that type,
or a function that does no routing at all, without changing anything else.

```python
import json

from without_asgi import Response, make_asgi_app
from without_web import INT, Router, get, path_param

uid = path_param("id", INT)  # one token: a pattern segment AND a typed read


@get(t"/users/{uid}", uid)  # t-string pattern; `@get` returns a Route value
async def show_user(state, user_id: int):  # user_id is an int, no `assert isinstance`
    body = json.dumps({"id": user_id}).encode()
    return Response(status=200, headers=((b"content-type", b"application/json"),), body=body)


router = Router(routes=(show_user,), fallback=not_found)
app = make_asgi_app(lifespan, http=router.dispatch)
```

`without-web` has no serializer.
A handler builds its own `Response` from a status, headers, and bytes,
so the application chooses the encoding.
To pair encoded bytes with their `content-type`, use
[`json_content` and `Response.from_content`](../without-asgi/index.md#content-a-body-and-what-it-is)
from `without-asgi`, which take the encoder as an argument.

## A router dispatches on the scope, never the body

`make_asgi_app` types the router as `(T, HttpScope) -> HttpHandler`.
The router never receives the inbound stream, so it cannot read the body.
It selects a handler from the method and the path alone,
as a pure function that always returns a handler.
An endpoint may parse the query, the headers, and the body,
but parsing them does not change which handler was selected.

The router does have to parse path parameters,
because only the route pattern says that `/users/42` binds `id=42`.

## Patterns: literal strings and t-strings

A route pattern takes one of two forms:

- **A plain string, for a path with no parameters.**
  `@get("/todos")` matches that path literally.
- **A [t-string](https://peps.python.org/pep-0750/), for a path with parameters.**
  `@get(t"/todos/{todo_id}", todo_id)` interpolates a token,
  where `todo_id` is a `path_param(...)` or `catch_all(...)` value.
  A parameter must occupy a whole segment.

You pass the token twice: once inside the pattern and once as an argument.
In the pattern it is the segment to match, parsed by its converter.
As an argument it is the typed read.
Both are needed because a `Template` erases the types of its interpolations,
so the handler's parameter type has to come from the argument list.
The name, the converter, the schema, and the parsed type
are still declared once, on the token.

## Layering: each layer owns the schema it parses

The code that parses or produces a value is the only place
that declares that value's schema:

- The router owns the method, the path, and the path parameters.
- The handler owns the query, the headers, the request body, and the responses.
  Each input's schema is carried by the extractor that parses it.

OpenAPI merges those descriptions
(see [OpenAPI](#openapi-recover-a-description-from-structure)).

## Matching: a radix tree (trie)

The `Router` splits each pattern on `/` and folds all of them
into one immutable [trie](https://en.wikipedia.org/wiki/Trie).
A node maps a segment (a literal, a typed parameter, or a catch-all)
to a child node.
The last node of a route holds a `{method -> endpoint}` map.
Matching a request is a pure walk of that tree.

The tree's structure decides three things that you would otherwise write by hand:

- **Precedence.**
  At each node the walk tries the literal children first,
  then the typed parameters, then the catch-all.
  Among parameters, it tries `STR` last, since `STR` accepts any segment.
  The order of routes that use different converters therefore rarely matters:
  it only breaks ties between two converters other than `STR`.
- **405 against 404.**
  When the walk reaches a node whose method map lacks the request's method,
  the router responds with a `405` and an `Allow` header.
  When the walk finds no node, the router calls the `fallback`,
  which typically returns a `404`.
  A router that compares `method == m and path == p` cannot tell these apart.
- **Delegation.**
  An opaque sub-application is a leaf at its prefix.
  Routes you own need no router support to be mounted:
  `mount(...)` adds the prefix to the routes before the router sees them
  (see [Mounting](#mounting)).

A converter can reject a segment, as `INT` rejects `abc`.
The walk then backtracks and tries the next sibling in the order above.

### Converters parse, they don't validate

A `Converter` pairs a `str -> value` parser with the JSON Schema
of what it parses into, and carries its own `name`.
The built-in converters are the values `STR`, `INT`, `FLOAT`, `UUID`,
and `PATH`, which is the one `catch_all` uses by default.

A converter raises `ValueError` to reject a segment.
That branch then fails to match and the walk backtracks,
so a segment that no route accepts ends as a 404
and never as an error inside a handler.

To add your own converter, construct a `Converter` and pass it to `path_param`.
The token carries the converter into the trie,
so there is no registry to add it to.

`choice` builds a converter from an enum
and matches a segment against the members' values:

```python
class Profile(StrEnum):
    DEV = "dev"
    PROD = "prod"


profile = path_param("profile", choice(Profile))


@get(t"/deploy/{profile}", profile)
async def deploy(state: State, chosen: Profile) -> Response: ...
```

The handler receives `Profile.PROD`, not `"prod"`.
`/deploy/staging` matches no member, so the request reaches the `fallback`
rather than the handler.
The members' values become OpenAPI's `enum` for that parameter.
`url_for(deploy, {"profile": Profile.PROD})` renders `/deploy/prod`,
because the same converter renders the member back to text.

`choice` reads the member's _value_ in both directions,
so a plain `Enum`, an `IntEnum`, and a `StrEnum` all work.
The distinction matters when rendering:
`str(member)` on a plain `Enum` is `"Profile.PROD"`,
which is the Python spelling and not the URL's.
A `Converter` therefore has a `render` function, the inverse of `parse`.
It defaults to `str`.
Supply your own when a value's text form is not its URL form.

### A converter is the trie's branch key

If you write your own converters,
you need to know when two routes share a branch of the tree.
Two parameter segments share a branch when their converters compare **equal**,
and equality compares `name` and `parse` together.
`schema` and `render` are excluded because matching uses neither:
OpenAPI and `url_for` read them from the route's own segments.

Comparing `parse` is what makes sharing safe.
Every route that writes `path_param("id", INT)` holds the same `INT` value,
so the whole application shares one `int` branch per node.
Two converters with different `parse` functions stay distinct
even when they have the same name,
so neither route can receive a value that the other's converter produced.

**Build a custom converter once, at module level, and share the value.**
Two equivalent converters built at two call sites do not compare equal,
because Python compares functions by identity:

```python
# Do this.
SLUG = Converter(name="slug", parse=_parse_slug, schema={"type": "string"})


# Not this: each call builds a fresh closure, so the two do not merge.
def slug() -> Converter[str]:
    return Converter(name="slug", parse=lambda raw: raw.lower(), schema={"type": "string"})
```

If you get this wrong, both routes still resolve by backtracking,
so nothing visibly breaks.
Two things are lost: the walk may convert the segment once per branch instead of once,
and the `Router` cannot detect a genuine duplicate between the two routes.

**Put `@cache` on a function that builds a converter.**
Repeated calls with the same arguments then return the same value.
`choice` does this:

```python
@cache
def choice[E: Enum](enum: type[E]) -> Converter[E]: ...
```

`choice(Profile)` in two modules returns the same converter,
so the two routes share one branch.
Two different enums return different converters,
even when their names and values are identical,
because their `parse` closures differ.

### Two routes cannot differ only in a parameter's name

The branch is keyed on the converter,
so the name of a parameter belongs to the route and not to the tree.
Each route reads its value under its own name.
These two routes coexist and share one `int` branch:

```python
uid = path_param("id", INT)
member = path_param("member", INT)


@get(t"/u/{uid}/profile", uid)  # binds `id`
async def profile(state: State, value: int) -> Response: ...


@get(t"/u/{member}/posts", member)  # binds `member`
async def posts(state: State, value: int) -> Response: ...
```

Two routes whose whole path differs only in the name are a mistake,
because the same paths match both.
The `Router` raises a `duplicate route` error when you build it:

```python
@get(t"/u/{uid}", uid)
async def one(state: State, value: int) -> Response: ...


@get(t"/u/{member}", member)
async def two(state: State, value: int) -> Response: ...


Router(routes=(one, two), fallback=not_found)  # ValueError: duplicate route
```

The error applies even when the two routes have different methods.
To put a `GET` and a `POST` on one path, use the same token in both patterns.

## Reading the request: extractors

An `Extractor[C, V]` is a pure function from a request context `C` to a value `V`,
paired with the OpenAPI fragment that describes the value.
These functions build one:

| Extractor | Reads |
|---|---|
| `path_param`, `catch_all` | a path parameter the router already parsed |
| `query_param` | every value of one query parameter |
| `header_param` | every value of one header |
| `body` | the buffered request body |
| `http_scope`, `websocket_scope` | the unparsed scope |

`http_scope()` and `websocket_scope()` can sit beside the parsing extractors,
so a handler can take the raw scope and parsed parts of it together.

### Rejecting a request

An extractor raises to reject a request.
It never affects which handler runs.
When its `parse` function raises a `ValueError`,
the extractor raises an `ExtractionError` with two attributes:

- `field` names the query parameter or header that failed.
  It is `None` for the body, which has no name.
- `cause` is the original exception.

Your [exception handler](#exception-handlers) maps that error to a status.
For example, `case ExtractionError(cause=ValidationError())` can return a 422,
and `case ExtractionError()` a 400 that names the `field`.
Because rejections have a type of their own,
a plain `ValueError` raised inside a handler is still a 500
and is not reported as the client's mistake.

### The context type decides where an extractor fits

Some extractors make no sense on some routes:
a streaming route has no buffered body to read,
and a WebSocket handshake has no body at all.
The context type `C` turns that mistake into a type error.
There are four context types:

| Context | Adds | Needed by |
|---|---|---|
| `RequestHead` | a scope of either protocol, and the parsed path and query | `path_param`, `catch_all`, `query_param`, `header_param` |
| `HttpRequestHead` | the scope narrowed to `HttpScope` | `http_scope` |
| `WebsocketRequestHead` | the scope narrowed to `WebsocketScope` | `websocket_scope` |
| `BufferedRequest` | an `HttpRequestHead` with the buffered `body` | `body` |

An extractor is
[contravariant](https://typing.python.org/en/latest/spec/generics.html#variance)
in `C`: one that needs less than the route provides is accepted.
An `Extractor[RequestHead, V]` therefore works on any route.
mypy rejects a `body` extractor on a streaming or WebSocket route,
and an `http_scope` on a WebSocket route, where you write the route.
No runtime check is involved.

### Binding extractors to a handler

`handle(*extractors, fn=...)` builds an endpoint.
Its overloads tie each extractor's type to a parameter of `fn`,
so passing `path_param("id", INT)` to an `fn` that expects a `str`
is a mypy error, with no runtime introspection.

`handle` buffers the request body before it calls `fn`,
so that a `body` extractor can read it.
The output is separate from that choice, and depends on what `fn` is:

- **An `async def` that returns a `Response`** sends one buffered response.
- **An `async def` that contains `yield`** streams `Outbound` events.

A plain `def` that returns a `Response` is a type error,
because a handler must be able to `await` I/O.

The decorators `get`, `post`, `put`, `patch`, `delete`, `head`, and `options`
are `handle` with a method and a pattern.
`@get(pattern, *extractors)` keeps the route beside its handler.
It returns a `Route` value and registers nothing,
so you still assemble the application with `Router(routes=(...))`.
The `Router` merges routes that share a pattern,
so `@get` and `@post` on one path become one method map.

### Streaming the request body

Buffering is wrong for a large upload,
or for a handler that should respond while the request is still arriving.
`handle_stream(*extractors, fn=...)` leaves the body unread.
It passes the inbound stream to `fn` as a trailing `Stream[Inbound]` argument,
and `fn` reads the chunks as they arrive.
Each method decorator has the same form as an attribute:
`@post.stream(pattern, *extractors)` is to `handle_stream`
what `@post` is to `handle`.

The overloads tie the extractor types in the same way,
with `HttpRequestHead` as the context.
A `body` extractor is a type error there,
because a streaming route exists to avoid the buffering that `body` needs.
The output works as it does for `handle`.
Input and output can therefore each be buffered or streamed, in any combination:
you choose the input when you build the route,
and the output by what the handler returns or yields.

The inbound stream is a plain argument and not an extractor.
An extractor reads a `RequestHead`, a value that is parsed once
and can be read any number of times.
A live stream can be consumed only once.

For an example, see `POST /todos/import` in `integration.todos`.
It folds a newline-delimited stream into the list
and acknowledges each line while later chunks are still in flight.

### Combining extractors into one value

A handler takes at most ten extractors.
To pass more, or to parse a group of inputs into one model,
use `into(make, *extractors)`.
It calls `make` (a constructor or a factory)
with one positional argument per extractor.
The types are tied in the same way,
and the combined extractor keeps the OpenAPI fragments of its parts.

A frozen dataclass or a `NamedTuple` constructor works as `make` directly.
A pydantic model takes keyword arguments only, so wrap it in a small factory:
`into(lambda a, b: M(x=a, y=b), ea, eb)`.
If its validators reject the input,
the `ValidationError` arrives as the `cause` of an `ExtractionError`.

### Writing an endpoint without extractors

An endpoint is any callable of the type `Endpoint[T, S, H] = (T, Match[S]) -> H`.
`Match` carries the scope and the path parameters the router parsed.
`buffered` adapts a `(state, match, body) -> Response` function to that type.

## Mounting

Mounting a sub-application means one of two things,
depending on whether you can see its routes.
`without-web` has a separate function for each.

**When you own the routes, use `mount`.**
`mount(prefix, *middleware)` returns a transform.
It adds the prefix, and any middleware, to each route you give it,
and returns ordinary routes whose path already includes the prefix:

```python
api = mount("/api", require_auth)          # a reusable mount point

routes = api(list_users, create_user)      # -> rebased routes, /api/... behind auth

@mount("/api")                             # or as a decorator on one route
@get(t"/users/{uid}", uid)
async def show_user(...): ...
```

A mounted route holds its full path in its own segments.
The router needs no wrapper object for it,
and matching, OpenAPI, and `url_for` all read the full path from the route
(see [Reverse routing](#reverse-routing-url_for)).
Mounts nest: `mount("/api")(mount("/v1")(route))` is `/api/v1/...`.

This also lets a package distribute a group of routes that link to each other.
The package ships a factory `build(prefix, ...)` that builds and mounts them,
and the application that uses the package picks the prefix.

A mounted route keeps the OpenAPI description of its endpoint.
The description says nothing about the middleware,
so if a prefix requires a header or can answer `401`,
declare that on the endpoints under it.

**When you cannot see the routes, use `delegate`.**
`delegate(prefix, app)` hands every path under the prefix to another `HttpRouter`,
such as a legacy or third-party application.
The application receives the scope with the prefix appended to
[`root_path`](https://asgi.readthedocs.io/en/latest/specs/www.html#http-connection-scope).
`path` stays whole, because in ASGI `path` includes `root_path`.
`mount` can add a prefix to a `delegate` as well:
`mount("/admin")(delegate("/legacy", app))` sits at `/admin/legacy`,
and the application sees that as its `root_path`.

`ws_mount` and `ws_delegate` do the same for WebSocket routes
(see [WebSocket routing](#websocket-routing)).

### Serving under a `root_path`

If a server or a `delegate` sets `root_path`,
the router removes it from the front of `path` and matches what is left.
With a `root_path` of `/api`, a request for `/api/todos` matches the route `/todos`,
so the routes don't change with where the application is deployed.
Handlers still see the whole `path` in the scope.

A `path` that doesn't start with `root_path` is matched as it is,
because some servers and proxies remove the prefix themselves.
A `delegate` puts the prefix back before it calls its application,
so the application always receives a `path` that starts with its `root_path`.

## Static files

`static_files(prefix, assets)` returns a `GET` and `HEAD` `Route`
that serves an [`Inventory`](../without-asgi/index.md#serving-a-tree-of-assets)
built by `without-asgi`:

```python
from without_asgi import inventory
from without_web import Router, static_files, url_for

assets = inventory(Path("dist/assets"))
styles = static_files("/assets", assets)

router = Router(routes=(styles, *api_routes), fallback=not_found)
url_for(styles, {"rest": "app.a1b2c3d4.css"})  # -> /assets/app.a1b2c3d4.css
```

`without-asgi` reads the files and chooses between `200`, `206`, `302`, `304`,
and `416`, since none of that needs a router.
`without-web` adds the prefix match and `url_for`.
The returned `Route` is an ordinary value, so `mount` works on it too.
It contributes no summary or responses to OpenAPI.

The part of the path after the prefix is the inventory key.
A request is a dictionary lookup, and no filesystem path is built from it, so
[directory traversal is not possible](../without-asgi/index.md#there-is-no-directory-traversal).

A request for the bare prefix is a `404`,
because a catch-all does not match an empty remainder.
Such a request asks for a directory listing, and an inventory serves none.

Routing ignores a trailing slash:
`split_path` strips it from request paths and from patterns.
With an inventory built with `index=`,
`/assets/guide` and `/assets/guide/` are therefore the same key.
Only `scope.path` still distinguishes them, so `serve_asset` issues the
[redirect to the canonical form](../without-asgi/index.md#index-files-and-the-trailing-slash)
and the router does not.

### Serving a single-page app

A single-page app's `index.html` has to be the response to client-side links
that match no asset, so a mount cannot serve it.
Serve it from the router's `fallback`, which receives every unmatched path:

```python
async def spa(state, scope: HttpScope) -> Reply:
    return await serve_asset(scope, assets, "index.html")


router = Router(
    routes=(static_files("/assets", assets), *api_routes),
    fallback=handle(http_scope(), fn=spa),
)
```

A `fallback` is an `HttpEndpoint`, the same type as a route's methods,
so `handle` builds one from an ordinary handler.
Here `http_scope()` is the extractor that passes the scope to `spa`.

## Middleware: router-wide, per-prefix, or per-route

A `Router`'s `middleware` runs on every dispatch,
including requests that reach the `fallback` or a `405`.
To run middleware on only part of an application, pick by the part:

- **For a prefix, pass it to `mount(prefix, *middleware)`.**
  It runs for every route placed under that mount and for nothing else,
  which suits a concern like authentication on `/admin`.
  `integration.todos` does this
  with `admin = mount("/admin", require_authorization)`.
  Mount middleware has the type `HttpMiddleware[object]`,
  so it cannot depend on the application's state type.
- **For one route, use `with_middleware(endpoint, *middleware)`.**
  It wraps one endpoint and returns another, so it applies per method:
  `route("/admin", get=with_middleware(list_admins, require_auth))`.
  This middleware can use the state type.

All three take the same `Middleware` type from `without-asgi`,
a `(handler, state, scope) -> handler` function that `stack` and `wrap` compose.
A middleware can read the connection state,
and it can return a different handler,
such as one that sends a 401 without calling the endpoint.

## Exception handlers

`catching(recover)` is a middleware that turns an exception into a `Response`.
It wraps an endpoint and watches its outbound stream.
You write `recover`,
an `(Exception) -> Awaitable[Response | None]` function,
and it returns `None` to let the exception propagate:

```python
async def recover(exc: Exception) -> Response | None:
    match exc:
        case TodoNotFound():
            return Response(status=404, ...)   # exc is TodoNotFound here
        case _:
            return None                        # propagate

router = Router(routes=(...), middleware=stack(catching(recover)))
```

There is no registry that maps exception types to handlers.
In a `match`, each case narrows `exc` to its real type,
where a registry would need a cast.
`recover` can also re-raise, chain exceptions, or do async work.

`catching` is ordinary middleware, so you decide where it sits in the stack.
An outer `catching` handles what an inner one returns `None` for.

`catching` can replace the response only until the handler emits
its `ResponseStart`.
After that the status line has been sent, and the exception propagates.
`EarlyHint` and `ResponseDebug` events come before `ResponseStart`,
so an exception that follows only those can still be mapped.

`catching_websocket` is the equivalent for WebSocket routes.
Its `recover` returns a `WebsocketClose`,
and its cutoff is the `WebsocketAccept` event.

## OpenAPI: recover a description from structure

`openapi(router, schema_for=...)` turns a route table into an OpenAPI document.
It is a pure function that merges two halves of each route:

- **The router's half:** the path, the methods, and the path parameters,
  whose schemas come from the converters in the route's segments.
- **The endpoint's half:** the query, headers, and body,
  which `handle` and the method decorators collect from the extractors,
  and what you pass them: `summary`, `description`, `operation_id`, `tags`,
  `security`, and `responses`.

Each schema is therefore declared only where the value is parsed.
A `delegate` contributes nothing, because its routes are not visible.
Mounted routes keep their endpoint's half (see [Mounting](#mounting)).

`without-web` depends on no schema library.
An extractor's `schema` is either a finished JSON Schema mapping or a type.
If you pass types, also pass `schema_for`, a `type -> schema` function
such as a wrapper around pydantic's `model_json_schema`.

A request or response body is a `Body(media_type, shape)`,
and there are two shapes:

- `Single(schema)` is one whole document, rendered as OpenAPI's `schema`.
- `Sequence(item_schema)` is a sequence of items,
  for a media type such as NDJSON, `text/event-stream`,
  or `application/json-seq`.
  It renders as `itemSchema`, which describes one item.

`itemSchema` was added in
[OpenAPI 3.2](https://spec.openapis.org/oas/v3.2.0.html#media-type-object),
so the document declares version `3.2.0`.

A `Body` is documentation only.
The application names the media type and the handler emits the bytes,
so nothing checks that the two agree.
For Server-Sent Events, [`event_stream`](../without-asgi/sse.md)
produces the bytes, and a handler can return it like any other `Reply`.

### Declaring security

Describe each scheme once, in `openapi`,
and name the schemes an operation needs in its `security`:

```python
@post("/login", credentials, security=())
async def login(state, given): ...


@delete(t"/users/{uid}", uid, operation_id="deleteUser", security=({"oauth": ("admin",)},))
async def delete_user(state, user_id): ...


openapi(
    router,
    security_schemes={
        "bearer": {"type": "http", "scheme": "bearer"},
        "oauth": {"type": "oauth2", "flows": {...}},
    },
    security=({"bearer": ()},),  # every operation that declares none
)
```

`security` is a tuple of alternatives, and a request has to satisfy one of them.
Each alternative maps the names of the schemes it needs, all of them, to scopes.

- Leave `security` out, and the operation inherits the document's.
- `security=()` says that the operation needs no authorization.
- An empty alternative, `{}`, makes authorization optional.

Like a `Body`, this is documentation only: it checks no credentials.

`openapi` raises a `ValueError` for a scheme missing from `security_schemes`,
and for an `operation_id` on two operations, which OpenAPI requires to be unique.
OpenAPI also lets a requirement name a scheme by URI, which `openapi` doesn't support.

### Describing a streamed request

A streaming-input route has no `body` extractor to take a schema from,
so declare the body on the decorator:
`@post.stream(..., request_body=Body("application/x-ndjson", Sequence(...)))`.

## Reverse routing: `url_for`

A link built by hand breaks when the route's path changes.
`url_for(route, values)` builds the path from the route itself:

```python
show_user = get(t"/users/{uid}", uid)  # a Route value you hold


@post("/users", new_user_body)
async def create_user(state, new):
    location = url_for(show_user, {"id": created.id})  # -> "/users/<id>"
    return Response(status=201, headers=((b"location", location.encode()),), body=...)
```

`url_for` is a plain function of the route.
It needs no router, because a route holds its full path,
including any prefix that `mount` added.
That has three consequences:

- **You refer to a route by its value, not by a name.**
  There is no table of route names to keep in sync.
- **Any code that holds the route can link to it.**
  The handler above does not need the router that it is itself part of,
  so there is no cycle between them.
  A WebSocket handler can link to an HTTP `Route` with the same call,
  and `url_for` accepts a `WebsocketRoute` too.
- **`url_for` checks each value.**
  It renders the value and parses the result with the segment's converter.
  It raises if the converter rejects the text
  or if the parsed value differs from the one you passed.
  It also raises if a single-segment value contains a `/`,
  or if a parameter is missing or unknown.
  Only a `catch_all` value may contain a `/`.
  It raises for a path that a browser would resolve to somewhere else, too:
  one that starts with `//`, which names another host,
  or one with a `.` or `..` segment.

The result is percent-encoded, so you can put it straight into a link or a header:
the value `"a b?c"` appears as `a%20b%3Fc`.
It starts at the router's own root.
If the application is served [under a `root_path`](#serving-under-a-root_path),
put `scope.root_path` in front of it.

`integration.todos` uses this in both directions.
The `201` response of `create_todo` carries a URL built from `show_todo`,
and the `/todos/session` WebSocket handler puts the same URL in its replies.

## WebSocket routing

`WebsocketRouter` uses the same trie as `Router`, without the method maps.
A connection either matches a path or reaches the `fallback`,
so there is no 405.
Pass its `dispatch` to `make_asgi_app(websocket=...)`.
`ws_mount(prefix, *middleware)` and `ws_delegate(prefix, app)`
work as `mount` and `delegate` do (see [Mounting](#mounting)).

`@ws(pattern, *extractors)` is the WebSocket form of `@get`.
It ties the extractors to the handler's parameters
and returns a `WebsocketRoute`.
Its context is `WebsocketRequestHead`,
so `body` and `http_scope` are type errors:
a handshake has no body, and its scope is a `WebsocketScope`.

As with `@post.stream`, the handler takes the live stream
as its trailing argument, here a `Stream[WebsocketInbound]`,
and yields `WebsocketOutbound` events.
State for the length of the connection is a local variable in the handler.
`/todos/session` in `integration.todos` shows this:
it carries a working `TodoList` across the frames of one connection.

The `todos` example in the `integration` package is a complete
HTTP and WebSocket service built on this package.
