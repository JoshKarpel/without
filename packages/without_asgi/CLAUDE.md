# CLAUDE.md for `without-asgi`

## Reference the ASGI spec

The scope and message types in this package must track the
[ASGI specification](https://asgi.readthedocs.io/en/latest/index.html).
Before changing one, read the relevant page and work from its field list:

- [HTTP and WebSocket scopes](https://asgi.readthedocs.io/en/latest/specs/www.html)
- [Lifespan scope](https://asgi.readthedocs.io/en/latest/specs/lifespan.html)

If Read the Docs rate-limits you, read the source in the `django/asgiref` repo,
under `specs/`
([`www.rst`](https://raw.githubusercontent.com/django/asgiref/main/specs/www.rst),
for example).

## Coverage

The scope dataclasses in `scope.py` model every field the spec defines,
with per-field docstrings quoting the spec.
The `parse_*` functions enforce which fields are required
and supply the spec's defaults.
`parse_scope` consumes `type` to pick the dataclass, so no dataclass stores it.

HTTP, WebSocket, and lifespan events are each modeled in both directions.
Outbound events, which an app builds,
carry the spec's optional-field defaults on the dataclass.
Scopes and inbound events, which the parser builds, don't.
The parser always supplies every field, so a default there would hide a bug.

Every extension in the spec's reference docs is modeled, TLS included:
`parse_tls` reads it out of a scope's generic `extensions` mapping.

The models match the spec as of 2026-06-23
(HTTP and WebSocket version 2.5, lifespan version 2.0, TLS extension version 0.2).
When revising them, watch for two details:

- The default for `asgi.spec_version` differs by scope:
  `"2.0"` for HTTP and WebSocket, and `"1.0"` for lifespan.
- The whole `asgi` mapping may be missing, and `version` then defaults to `"2.0"`,
  as the spec's Applications section instructs.
  Real producers omit it:
  starlette's `TestClient` sends a lifespan scope with no `asgi` key.

## Where built-in middleware lives

One rule places middleware across the three HTTP packages:
a middleware lives in the lowest package whose vocabulary it needs,
and in the package that owns the request and response types it wraps.

- **`without-asgi`** holds HTTP middleware that needs only
  `HttpScope`, `Inbound`, `Outbound`, and `Response`.
  It wraps the handler rather than the socket,
  so it works under any router and any server, uvicorn included.
  This is the default home.
  `limit_concurrent_requests` and `limit_request_body` live in `routing.py`,
  and `compress` in `compression.py`.
  Default response headers, a per-request timeout, request-ID injection,
  trust-gated proxy headers, and CORS preflight would also belong here.
  Access logging has the same shape and deliberately doesn't ship,
  because what goes in the line is deployment policy
  (see the server positions in `docs/without-http/alternatives.md`).
- **`without-web`** holds route-aware middleware:
  anything keyed on the matched route, anything that maps exceptions to responses,
  route-scoped middleware, and anything that reads OpenAPI metadata.
  Only that package can see route metadata.
- **`without-http`** holds client middleware,
  since a `Client` (`ClientRequest -> ClientResponse`) is defined there:
  authentication, redirects, cookies, and content codings.
  Its server keeps only what runs below the app and so can't be middleware,
  which is the wire protocols and TLS.
  It has no limit on accepted connections:
  the kernel's listen backlog and `limit_concurrent_requests` cover that.

Server and client share one `stack`, which lives in `without-streams`
and composes any `(handler, *context) -> handler` function.
`routing.py` re-exports it.
A concept such as decompression can therefore appear once on each side,
differing only in the request and response types it wraps.

To write a middleware here:

- If it reads the connection state, write it directly
  as a `(handler, state, scope) -> handler` function.
  The handler comes first to match `stack`.
- If it only transforms streams by scope, use `wrap`.
- If it shares state across requests (a rate-limit budget, a cache),
  build that state once, when the middleware is constructed,
  and capture it in the closure.
  Don't reach for a global.

## Why a client-side SSE parser lives here

`sse.py` holds both directions of Server-Sent Events,
although only clients call `parse_events`.
The placement rule for middleware applies here too:
this is the lowest package whose vocabulary the format needs.

- **The encoder's users might not have `without-http`.**
  A `without-asgi` app under uvicorn is a supported deployment.
  If `event_stream` lived in `without-http`,
  that app would have to install h11, h2, wsproto, and aiohappyeyeballs
  and use none of them.
- **The two halves stay together because they must agree byte for byte.**
  The round-trip property test is the main thing that proves they do.
- **This package already owns formats that only clients send.**
  `multipart_content` encodes a request body for `without_http.request`.

The reconnecting loop, `without_http.subscribe`, does not live here.
It needs the client to reconnect with:
the `ClientResponse` it opens for each attempt,
and the timeouts it treats as a dropped stream.

What decides placement is whether the code needs a transport,
not whether it is pure.
`with_heartbeat` reads a clock, so it isn't pure,
but it needs only a stream and an interval, so it belongs here.
State in each function's docstring whether it is pure.

## Don't surface `scope["state"]`

The spec's `state` namespace passes data from the lifespan into each request:
the server puts a shallow copy into every connection's scope.
`without-asgi` deliberately doesn't model it.
`make_asgi_app` already passes the lifespan's value to routers explicitly,
through its internal `_Cell`,
so `scope["state"]` would be a second path for the same state.
