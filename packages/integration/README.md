# integration

This package tests the `without` packages working together.
To test how a package works with the others,
add it to this package's dependencies and put the tests here.

It also holds example applications,
which check that the packages' interfaces are enough to build something real.
Each example has its pure logic in modules that do no I/O,
separate from the code that talks to the outside world.

It is never published.
Its name is outside the `without*` family that the publish workflow uploads,
and a `Private :: Do Not Upload` classifier makes PyPI reject it
if it is uploaded anyway.

## `kv`: a key-value server

`kv` is a toy server with a line protocol similar to Redis's.
It shows a stream processor that keeps state for as long as the server runs
while it handles requests and sends replies.

- `kv.core` is pure.
  It parses a line, folds it into an immutable `Store`, and renders a reply.
- `kv.shell` has a transport that works for any line-based server,
  and the wiring that runs the core over it.

## `durable`: order fulfillment

`durable` is an application of
[`without-durability`](https://without.help/without-durability/).
It has an order-fulfillment graph, a payout workflow,
the function a worker runs, and an HTTP API in front of them.
It contains only what a deployment supplies:
the work each pass does, and the endpoints that send it values.

The tests check that one durability store can replace another.
`tests/durable/stores.py` builds a `Durable` for each store
(memory, Redis, Postgres, and SQLite) behind a single fixture.
The `*_over_stores.py` test files then run the same workflows on every store,
including a saga, a suspension, and a flow through the API and a worker.
Each store's own package tests what is specific to that store,
such as its scripts, its statements, and the ways it can fail.

### Tests that need a running service

The Redis and Postgres tests use real servers.
`just test` starts the services in `compose.yaml` with docker or podman
and gives pytest their addresses in environment variables.
It stops them when it exits, even if the tests fail.

These tests carry the `compose` mark.
If a service's address isn't set, its tests are skipped.
That happens when the machine has no container engine,
or when you run pytest directly.
To leave them out altogether, pass `-m "not compose"`.

## `transform`: a text-transform service

`transform` is built on `without-asgi` with no web framework.
It shows that routing, middleware, and lifespan
can each be ordinary `without` wiring.

- `POST /transform` changes the case of the request body.
  `?mode=` overrides the default mode, and the body's size is limited.
- `GET /modes` reports the current settings.
- `/stream` is a WebSocket that transforms each text frame.

The default mode and the size limit come from a mounted directory.
`mounted.reparsed` parses it again whenever it changes
and keeps a `Context` up to date with the result.
Each HTTP request and each WebSocket connection
reads the settings once, when it arrives.
A reload therefore applies to the next request or connection,
and an open connection keeps the settings it started with.

The code is split between a pure core and an ASGI shell:

- `transform.core` knows nothing about HTTP.
  It has the `Mode` transforms over decoded text
  and the `TransformConfig` that holds the default mode.
  For a mode it doesn't recognize, it raises `UnknownMode`
  and leaves the choice of status code to the shell.
- `transform.router` is a small `Router`
  built from the routing tools in `without-asgi`,
  which has no router of its own.
- `transform.app` is the ASGI shell.
  Its handlers check the size limit, decode the body, parse the query,
  call the core, and render the result or the error as JSON.
  It also holds the middleware that wraps every route,
  and runs the settings watch for the server's lifetime
  through `make_asgi_app`.

The settings are split the same way.
`Settings.transform` is the core's `TransformConfig`,
and `Settings.http` is the byte limit, which only the shell reads.

The `request_digest` middleware shows how to use an optional ASGI extension.
If the server supports `http.response.trailers`,
the middleware sends a digest of the request body in a response trailer.
If not, it reads the whole body first and sends the digest in a header.

### The same core on the command line

`transform.cli` is a second shell over `transform.core`.
It reads lines from stdin and prints each one transformed.
It takes its default mode, and the prompt it prints before reading each line,
from environment variables, which it parses once at startup.
Only the I/O and the source of the settings differ between the two shells.
The core and `TransformConfig` are the same code.

## `todos`: a REST API

`todos` is a todo-list API built with `without-web`.
It is a familiar example that uses most of the router's features at once.
The comment after the imports in `todos/app.py` lists them.
Several are easier to understand in a running application than on their own:

- **Dispatch by method.**
  `/todos` accepts `GET` and `POST`,
  so a `PUT` gets a `405` with an `Allow` header rather than a `404`.
- **One token for a path parameter.**
  In `t"/todos/{todo_id}"`, `todo_id` names the segment in the path
  and also supplies the handler's `int` argument.
- **Two ways to nest routes.**
  `mount` puts the `/admin` prefix and an authorization check
  on each route under it.
  `delegate` hands everything under `/legacy` to another app,
  with the prefix removed from the path.
- **Errors mapped to statuses.**
  Exception handlers turn `TodoNotFound` into a `404`,
  and input that fails to parse into a `422`.
- **Input read as it arrives.**
  `POST /todos/import` is a `@post.stream` route that takes NDJSON,
  and `/todos/session` is a WebSocket.
  Both fold their input into a working list.
- **OpenAPI from the handlers.**
  Each handler is a function of typed values,
  and the extractors that supply those values also describe them.
  `todos_openapi()` combines those descriptions
  with the router's paths and methods.

`todos.core` is the pure, immutable `TodoList`,
which the [benchmarks](../benchmarks/README.md) also use.
`todos.app` passes `Router.dispatch` directly to `make_asgi_app`,
because it is already an `HttpRouter`.

## `blog`: a static site

`blog` is the example site
for [`without-site`](https://without.help/without-site/)
and [`without-markdown`](https://without.help/without-markdown/).
It has posts, paginated indexes, tag pages, an Atom feed, a sitemap,
and the `_headers` and `_redirects` files its host reads.
One function, `site(source, base)`, builds all of it
and returns a mapping from URL paths to bytes,
with precompressed copies included.

`just blog` serves it with the development server from `without-site`,
which rebuilds the blog when its content changes.
The `without-watch` command restarts that server
when any package's code changes.

The build runs in the three phases that the `without-site` guide describes.
Each is a separate function, so the site benchmark can time it alone:

- `parse_sources` turns each markdown post into a typed `Post`.
  pydantic parses the front matter,
  and the converter resolves `post:slug` links to URLs.
- `build_site` turns the posts into page trees, an Atom feed, and a sitemap.
- `encode_site` turns each of those values into bytes,
  and adds the stylesheet and the static files.

`site` then does the following:

- It checks the links and the redirects,
  that every file has a media type a browser can be sent,
  and that something links to every file.
- It adds the files the host reads.
- It adds the precompressed copies.
  The compressors are cached by content,
  so a rebuild compresses only what changed.

The sources are in `blog/content`, and the tests build them end to end.
Other tests change a copy of the sources, and check that the build refuses it:
they add a broken link, a file whose path collides with another,
or an image that nothing links to.

## Shared modules

- `mounted` parses a mounted directory, such as a Kubernetes `ConfigMap`,
  into a validated value, and parses it again on each change.
- `pool_reload` replaces an HTTP `ConnectionPool` when its settings change.
