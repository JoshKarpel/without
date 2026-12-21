# integration

Not a real package, and never published: the name deliberately sits outside the
`without*` family that the publish workflow globs, and a `Private :: Do Not
Upload` classifier makes PyPI reject it as a backstop. It is the aggregator where
`without` and every plugin are imported together and exercised as a whole. Each
new plugin is added to this package's dependencies so its interaction with the
rest gets a home for tests.

It also hosts validation artifacts that are not meant to be distributed. `kv` is
a toy line-protocol key-value server (Redis-ish) built on `without`, proving the
interface supports long-lived processor state and request/response. It splits into
`kv.core` (the pure keyspace: parse a line, fold it into an immutable `Store`,
render a reply) and `kv.shell` (a generic line-server transport plus the wiring
that runs the core over it), a small demonstration that `without` is a principled
way to write an imperative shell.

`durable` is the application half of the durable-workflow work: an order
fulfilment graph, a payout workflow, the body a worker runs, and an HTTP API in
front of it. The mechanism it exercises now ships as
[`without-durability`](https://without.help/without-durability/) and its three
stores, so what lives here is only what a *deployment* supplies: what a pass
actually does, and the endpoints that hand it values.

It is what keeps the substitutability claim honest. `tests/durable/stores.py`
builds one `Durable` per store (memory, Redis, Postgres, SQLite) behind a single
fixture, and `test_workflows_over_stores.py` runs the same saga, the same
suspension, and the same API-plus-worker flow against every one of them. A test
written once and run four ways says more about the interface than four suites each
proving it for one store. What each store *is* (its scripts, its statements, its
own failure modes) is tested in that store's own package.

Those tests drive real servers rather than fakes: `just test` starts the services
in `compose.yaml` with docker or podman, hands each published address to pytest
through the environment, and takes the stack down again from an exit trap. They
carry a `compose` mark and skip when that address is unset (no engine on the
machine, or pytest run directly), so `-m "not compose"` opts out up front.

`transform` is a text-transform service built on the `without-asgi` adapters.
`POST /transform` reads the request body, uppercases/lowercases/title-cases it
per a `?mode=` query override, and caps the size, with the default mode and the
limit both from a `Context` that `mounted.reparsed` keeps current from a mounted
directory. Each HTTP request and WebSocket
connection snapshots the config the moment it arrives, so a reload takes
effect on the next one rather than changing an open connection mid-flight (`GET
/modes` reports the current values, and a WebSocket `/stream` transforms each text
frame with its connect-time snapshot). It shows the
framework-shaped concerns (routing, middleware, lifespan) as plain `without`
wiring, and splits along the functional-core/imperative-shell line.
`transform.core` is pure and HTTP-unaware: the `TransformConfig` (just the default
`Mode`), the `Mode` transforms over decoded text, and the `UnknownMode` error it
raises rather than encoding a status. `transform.router` is a small
protocol-generic `Router` assembled from `without-asgi`'s routing tools, since the
adapters ship those but no router of their own. `transform.app` is the ASGI shell:
the HTTP and WebSocket handlers own the bytes (the size limit, the decode, the
query parse), call the core, and render its result or raised error as JSON; it
also holds the middleware stack applied across every route and the config-watch
kept for the server's lifetime via `without-asgi`'s `make_asgi_app`. Its config
splits in two, `Settings.transform` (the domain `TransformConfig`) and
`Settings.http` (the shell-only byte limit), so the core never sees a transport
concern. One middleware, `request_digest`, negotiates the
`http.response.trailers` extension (via `without-asgi`'s `extension` helper): it
returns the request-body digest in a response trailer when the server advertises
the extension, and falls back to a header (draining the body first so the header
is correct) when it does not.

`transform.cli` is a second shell over the *same* core, to make the portability
claim concrete. It reads lines from stdin and prints each one transformed,
taking its default mode and prompt prefix from settings parsed once from the
environment rather than from a reloading mount. The core and its
`TransformConfig` are unchanged between the two shells: only the I/O at the edge
and the config source differ, which is the narrow-waist payoff the project is
chasing.

`todos` is a user-facing exercise of the opinionated `without-web` router (where
`transform` hand-rolls one from `without-asgi`'s tools). It is the canonical
todo-list REST API, chosen because it hits the whole router design at once:
`t"/todos/{todo_id}"` is a typed path parameter (the same `todo_id` token names
the segment and is reused as the handler's `int` argument), `GET` vs `POST` on
`/todos` is method
dispatch (so a `PUT` is a `405` with `Allow`, not a `404`), `?done=` is a typed
`query_param` extractor, `/admin` is a `mount(...)` that bakes its prefix and auth
gate into the routes under it and `/legacy` an opaque `delegate(...)` (handed the
prefix-trimmed scope), `TodoNotFound`/`ValidationError` are
mapped to `404`/`422` by HTTP exception handlers, two endpoints read their input
*live* and fold it into a working list across the connection (`POST /todos/import`
as a `@post.stream` route over an NDJSON upload, and the `/todos/session`
websocket as the same fold kept open bidirectionally), and each `@get`/`@post`
handler is a plain function of typed values whose extractors also supply the
OpenAPI, so `todos_openapi()` merges the router's path/method half with each
endpoint's body/query/response half. `todos.core` is the pure, immutable
`TodoList`; `todos.app` is the `without-web` wiring, where `Router.dispatch` snaps
straight onto `make_asgi_app` because it already *is* an `HttpRouter`.

`blog` is the example static site for `without-site` and `without-markdown`: a small
blog with posts, paginated indexes, tag pages, an Atom feed, a sitemap, and the
`_headers` and `_redirects` files its host reads, built by one
function, `site(source, base)`, that returns the blog's files as a mapping from URL paths
to bytes, precompressed copies included. It is written in the three phases the
`without-site` guide describes, each a function of its own (`parse_sources`,
`build_site`, `encode_site`), so the site benchmark can time them apart, and
`just blog` serves it with `without-site`'s development server, restarted by
the `without-watch` command when any package's code changes.
`blog.parse` turns each markdown post into a typed `Post`: front matter is parsed by
pydantic, and the post's own converter resolves `post:slug` links to URLs as it
converts. `blog.build` turns posts into page trees and an Atom feed through `atom_feed`.
`blog.site` builds the sitemap, encodes each value by the call that suits it, reads the
static files with `read_tree`, checks the links, redirects, and that every file is
linked from somewhere, adds the host's files, and adds the precompressed copies
through compressors cached on content, so a rebuild compresses only what changed. Its sources are in
`blog/content`, and the tests build them end to end, then add a broken link, a
colliding file, or an image nothing links to, to a copy of them and check that the
build refuses it.
