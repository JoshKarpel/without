# without-asgi

`without-asgi` turns an [ASGI](https://asgi.readthedocs.io/) application's
`receive` and `send` callables into typed event streams, and back again.
It parses the raw event dicts a server sends into typed values,
and encodes typed values into the dicts a server expects.
It exposes `receive` as a `Stream` and `send` as a `Sink`.

The package leaves routing and handlers to the application,
which connects its own processors in its own code.
It ships only the middleware that needs nothing but this vocabulary,
and so works under any router and any server: `limit_concurrent_requests`,
`limit_request_body`, and [`compress`](#negotiated-response-compression).
The one ASGI protocol it runs for you is
[lifespan](https://asgi.readthedocs.io/en/latest/specs/lifespan.html),
because starting and stopping an app involves no application policy.
The [`without_asgi` API reference](../without-asgi/reference.md)
lists every name.

## Wiring one connection

An ASGI app is `async def app(scope, receive, send)`.
With the adapters, the body of that callable reads as ordinary stream wiring:

```python
from without_asgi import http_inbound, http_outbound, parse_http_scope


async def app(scope, receive, send):
    head = parse_http_scope(scope)
    handler = select(head)  # your routing, your processor
    outbound = handler(http_inbound(receive))  # Stream[Inbound] -> Stream[Outbound]
    await http_outbound(send)(outbound)  # drive ASGI send
```

ASGI's `receive` is already pull-based,
so `http_inbound` is a plain async generator with no queue behind it.
The stream lasts exactly as long as the request does:
it ends on the final body chunk, or when the client disconnects.

If your handler wants the whole body, fold that stream with `read_body`.
It joins the `RequestBody` chunks,
and raises `ClientDisconnect` if the client drops before the final one.

The `scope` (the method and path, for example) is known before the body arrives.
Routing is therefore a function from a scope to a `Processor`,
and no stream has to be split by event.

## Building an app with `make_asgi_app`

`make_asgi_app(lifespan, http=..., websocket=...)` does that wiring for every
connection, and runs the lifespan protocol around it.
It takes two kinds of argument: a `Lifespan`, and a router per protocol.

### The lifespan

A `Lifespan[T]` is a function that returns an async context manager yielding
a `T`: `() -> AbstractAsyncContextManager[T]`.
`make_asgi_app` enters it on `startup` and exits it on `shutdown`.
It reports an error in either step to the server,
as `lifespan.startup.failed` or `lifespan.shutdown.failed`.

A `Lifespan` names no ASGI types.
The same value can therefore set up a queue processor, a CLI, or a test,
and only the wrapper around it differs.
If your resources depend on each other,
nest their `async with` blocks inside the lifespan, which also orders teardown.

### The routers

For each connection, `make_asgi_app` parses the scope into an `HttpScope`
or a `WebsocketScope`, and passes it to that protocol's router
along with the value the lifespan produced.
The router returns the `Processor` that serves the connection:
an `HttpRouter[T]` is `(T, HttpScope) -> Processor[Inbound, Outbound]`,
and a `WebsocketRouter[T]` is the equivalent for WebSockets.

`make_asgi_app` then wraps `receive` into the inbound stream,
runs the `Processor`, and drains its outbound stream into `send`.
Your router and handler see only streams,
never the raw callables or the lifespan scope.
If a handler needs the raw `receive` and `send`,
write that connection's wiring by hand, as [above](#wiring-one-connection).

When a handler exits, `make_asgi_app` closes both streams.
A handler that abandons the request body early,
or whose client leaves in the middle of a response,
has its `finally` blocks run at that moment
instead of whenever garbage collection reaches the generator.

Each router defaults to one that refuses the connection,
so an app serves only the protocols it passes a router for.
An HTTP request to an app without an `http` router gets `501 Not Implemented`.
A WebSocket connection to an app without a `websocket` router is closed before
`accept`, which the server turns into a `403`.

## Building a router

What a route matches on and how dispatch falls back are application choices,
so this package ships no router.
The `without_asgi.routing` submodule has the parts to assemble one:

- `Middleware` is a function `(handler, state, scope) -> handler`.
  It is generic over the lifespan state `T`,
  and over the protocol's handler and scope types.
  `HttpMiddleware[T]` and `WebsocketMiddleware[T]` are aliases for each protocol.
  A middleware can read the same `T` the handler sees,
  and one that doesn't need the state ignores the argument.
- `stack` composes a sequence of middleware into one, with the first outermost.
  The result is itself a `Middleware`.
- `wrap` builds a middleware from an inbound stream transformer,
  an outbound one, or both.
  Each transformer receives the scope but not the state,
  which suits a logging or header middleware.
- `buffered` turns a `(state, scope, body) -> Response` function
  into an `HttpRouter`, for a handler that doesn't stream.
  You can use it as a decorator.

The `integration` package's `transform.router` shows a small `Router`
built from these, which dispatches both an HTTP and a WebSocket route.

If you would rather not write a router,
the sibling [`without-web`](../without-web/index.md) package is a complete one.
It has a trie with typed path parameters, `405` separate from `404`, mounting,
scoped middleware, exception handlers, and OpenAPI.
It connects to this package only through the `HttpRouter` type,
which its `Router.dispatch` satisfies.
Your own router therefore plugs in exactly as `without-web`'s does.
The `integration` package's `todos` example uses `without-web`.

### Transforming a body in middleware

A `Middleware` wraps the whole handler, which is a `Processor[Inbound, Outbound]`.
It can transform the inbound stream, the outbound stream, or both.
A request body is the `RequestBody` events on the inbound stream,
and a response body is the `ResponseBody` events on the outbound one,
so transforming a body means transforming those events.

There are two ways to do it:

- **Per chunk, which keeps the body streaming.**
  Wrap `inputs`, and yield each `RequestBody` again with its `body` transformed
  and its `more_body` unchanged.
  Pass a `Disconnect` through.
  The inner handler still receives the body incrementally.
- **Whole body, which buffers it.**
  Join the chunks with `await read_body(inputs)`,
  which raises `ClientDisconnect` if the body was cut short.
  Do the work, then yield one `RequestBody(body=..., more_body=False)`.
  The inner handler sees a complete body in a single event,
  so it can no longer stream.

A response body works the same way on the outbound stream.
The `transform` example's header middleware does this to rewrite `ResponseStart`.

## Testing without a socket

The parsing and encoding functions (`parse_http_scope`, `parse_inbound`,
`encode_outbound`, `encode_response`, and the lifespan equivalents) do no I/O.
To test an app, build a `scope`, a scripted `receive`, and a capturing `send`,
then call `app` directly.

The `integration` package has a worked example, a text-transform service.
It reads the request body, and it reads its config from a `Context`
that is reloaded whenever a mounted directory changes.

## `Content`: a body and what it is

Encoding a value produces two things: the bytes, and the `content-type`
that names their format.
A call site that handles them separately can send one without the other,
or with the wrong one.
`Content` pairs them, and carries no policy of its own:

```python
from without_asgi import Response, json_content

Response.from_content(201, json_content(todo))
```

The package ships four functions that produce one.
A text or msgpack encoder you write yourself has equal standing.

- `json_content(payload, *, dumps=...)` encodes JSON.
- `form_content(fields)` encodes `application/x-www-form-urlencoded`,
  the format that HTML forms POST and that OAuth2 token endpoints require.
  A mapping carries one value per name; pass pairs when a name repeats.
- `html_content(markup)` pairs already-rendered markup
  with `text/html; charset=utf-8`.
  It takes a `str`, so the application chooses how the markup is produced:
  [`without-html`](../without-html/index.md)'s `render`, a template engine,
  or a literal.
- `multipart_content(fields, files, *, boundary=None)` encodes
  `multipart/form-data`
  ([RFC 7578](https://www.rfc-editor.org/rfc/rfc7578)),
  the format that file-upload APIs take.
  Each field becomes a text part, and each
  `FilePart(name, filename, body, content_type)` a file part with its own type.
  It returns a [`StreamingContent`](#buffered-and-streaming-content),
  so a `FilePart` whose body is a `Stream[bytes]` is sent chunk by chunk
  and a large upload is never held whole.
  The boundary defaults to a random token;
  pass one when you need the same bytes every time.

### Choosing the JSON encoder

If your app needs sorted keys, a faster library,
or an encoder that knows its own types, pass it as `dumps`.
Nothing else at the call site changes:

```python
json_content(todo, dumps=lambda value: json.dumps(value, sort_keys=True))
```

The default is the standard library's `json.dumps`,
because a default should add no dependency.
It passes `allow_nan=False`, since `NaN` is not JSON:
the value fails in the sender rather than in whoever parses the response.
It leaves key order alone, since sorting is a policy only some callers want
and every response would pay for.

### Using a `Content`

`Response.from_content(status, content, *, headers=())` builds a response.
Your `headers` replace the ones the content set,
so a handler that sends `application/problem+json` passes that header here
and doesn't rebuild the body.

`without-http`'s client takes the same value as a request body:
`request(client, "POST", url, body=json_content(order))`.
Both sides of an exchange use `Content`, which is why it lives in this package.

A `Content` describes what its bytes _are_.
Compressing a request body or decoding a response transforms an exchange,
and that is a middleware's job.
[`compress()`](#negotiated-response-compression) does it here,
streaming the body instead of buffering it,
and `without-http` has middleware for the client.
Either applies to whatever you wrap with it.
To compress one request, wrap the client for that call:
`gzip_compress()(client)`.

### Buffered and streaming content

A `Content` is a value that the caller holds whole,
so it can be replayed and shared freely.
`StreamingContent` pairs the same headers with a `Stream[bytes]`,
for a body produced in chunks, and can be consumed only once.
`without-http`'s `request` accepts either as `body=`.
It frames a buffered body with a `content-length`,
and a streaming one as chunked.

To turn a `StreamingContent` into the equivalent `Content`,
call `await streaming.buffered()`, which reads all of its chunks.
There is no conversion the other way.
A producer whose size is unbounded, such as `multipart_content`,
returns a stream, and a caller who prefers a buffer makes that one call.

## Streaming events

`event_stream(events)` sends
[Server-Sent Events](https://html.spec.whatwg.org/multipage/server-sent-events.html)
as the outbound events a handler yields.
Each frame is one `ResponseBody`, so the server flushes it as it happens.
`with_heartbeat` wraps a stream that can go quiet.
It inserts a frame after a silent interval,
so that a proxy doesn't close the connection as idle.
`parse_events` is the opposite direction,
and turns any `Stream[bytes]` back into typed events.
See [Server-Sent Events](sse.md) for the frame types, the parser's rules,
and what to watch for in deployment.

## Streaming a file

`file_response(path)` returns the outbound stream that serves a file:
a `ResponseStart` with `Content-Type` and `Content-Length` filled in,
then the `ResponseBody` chunks.
It returns a `Stream[Outbound]`, so you can return it straight from a handler
or as a `without-web` `Reply`.

```python
from pathlib import Path

from without_asgi import Response, file_response


async def download(state, match) -> Reply:
    try:
        return await file_response(Path("/srv/report.pdf"))
    except FileNotFoundError:
        return Response(status=404, body=b"not found\n")
```

ASGI has two extensions that hand a file to the server instead,
`http.response.pathsend` and `http.response.zerocopysend`.
They pay off only when the server can send bytes without passing them through
Python, using a native `sendfile`, which a pure-Python asyncio server cannot do.
`file_response` therefore does the work itself:
it guesses the content type, finds the length,
and reads the file in chunks off the event loop.
A large file is never held in memory as one `bytes`.

It reads `chunk_size` bytes at a time through `asyncio.to_thread`.
The file is closed when the stream ends or is closed early,
such as when a client disconnects in the middle of a download.
`headers` are prepended to the response's own,
which is where a `content-disposition` goes.
A `HEAD` request works but isn't cheap: `file_response` always reads the file,
and the server drops the body.

### A missing file is still a `404`

`file_response` is a coroutine, not an async generator.
Awaiting it runs the `stat`, before it produces any event.
If the file is missing it raises `FileNotFoundError`
while nothing has been sent, so the handler above can still respond with a `404`.

`http.response.pathsend` cannot do this.
Its path is opened after the status and headers have been sent,
so a missing file can only truncate a response that already said `200`.

### How the content type is chosen

`file_response` guesses `Content-Type` from the file's suffixes
with `mimetypes.guess_file_type`,
and falls back to `application/octet-stream`.
Pass `content_type` to state it yourself.
`charset` defaults to `utf-8` and is appended to a textual type.
A stylesheet needs it, because CSS has no `<meta charset>`
for a browser to find.

A file such as `report.tar.gz` has a media type and a content coding.
What to send for it depends on whether the client asked for the file itself
or for the resource stored inside it:

| Function | Purpose | `logo.svgz` is sent as |
|---|---|---|
| `serve_file`, `inventory` | serves a resource | `image/svg+xml` with `Content-Encoding: gzip` |
| `file_response` | hands a file over | `application/gzip` |

`serve_file` and `inventory` state the coding.
Without it, a browser would receive gzip bytes labelled as an image
and try to render them.

`file_response` never states one,
because a conformant client decodes `Content-Encoding` in transit.
Someone who downloaded `report.tar.gz` would then save raw tar bytes
under that name, a problem known from Apache's `AddEncoding .gz`.
The type it sends names the coding,
since naming the decoded type would describe a tar while sending gzip.
It looks up the coding rather than the final suffix,
because the system's mime database maps `.svgz` to `image/svg+xml`,
which is the decoded type again.

Two cases are the same in all three functions.
A suffix that names only a coding, such as `archive.gz`,
is an opaque download and is sent as `application/octet-stream`.
In `serve_file`, an explicit `content_type` turns the coding off,
since it describes the bytes as they are stored.

### When to use something else

`file_response` always responds with the whole file.
It suits content that has no lasting identity,
such as a report rendered a moment ago or a file zipped for this one response.
Such a file has a new validator on every request,
so a conditional request could never match.
Advertising `Accept-Ranges` would invite a second request for a file
that may already be gone.

- For one file that persists, use
  [`serve_file`](#serving-one-named-file),
  which handles `Range` and conditional requests.
- For a directory of files, use an [`Inventory`](#serving-a-tree-of-assets).

### Reading ahead of the socket

By default `file_response` reads a chunk only once the server has taken
the previous one, so the disk and the socket never work at the same time.
The chunks are an ordinary `Stream`,
so you can add read-ahead with `spool` from `without-streams`:

```python
from without_streams import spool

return spool(await file_response(path), ahead=2)
```

`spool` runs the reads in a background task and passes chunks through
a bounded queue, so one read overlaps the previous chunk's send.
`ahead` bounds the memory held, and a full queue pauses the reads.

## Conditional and range requests

Two HTTP mechanisms avoid sending bytes a client doesn't need.
A client resuming a download or seeking in a video sends `Range`,
and gets a `206` with a `Content-Range`, or a `416` if the range is outside
the file.
A client checking its cached copy sends `If-None-Match` or `If-Modified-Since`,
and gets a `304` if that copy is current.

One pure function, `selection_for`, makes the whole decision:

```python
selection_for(
    size=stat.st_size,
    method=scope.method,
    request_headers=scope.headers,
    etag=validator,
    last_modified=modified,
) -> Whole | Head | Span | NotModified | Unsatisfiable
```

It implements [RFC 9110 §13](https://www.rfc-editor.org/rfc/rfc9110#section-13)
and [§14](https://www.rfc-editor.org/rfc/rfc9110#section-14).
It takes a size, two validators, and the request's headers, and never a file,
so the same rules apply to bytes from a disk, from memory, or from elsewhere.
You can test all of them as a table, without a filesystem.

`Head` is separate from `Whole` to keep a `HEAD` request cheap.
It announces exactly what a `200` would, `Content-Length` included
([§9.3.2](https://www.rfc-editor.org/rfc/rfc9110#section-9.3.2)),
and reads nothing.
If `HEAD` produced a `Whole`, `curl -I` and every uptime check
would read the entire file for the server to discard.

### Serving one named file

`serve_file(scope, path)` applies those rules to one file.
Like `file_response` it runs the `stat` when awaited,
so a missing file, a `304`, and a `416` are all settled
before anything is sent.
Its `304` also repeats the `Content-Type` and any `Content-Encoding`,
for the reason [an asset's does](#why-a-304-repeats-the-content-type).

The validator it derives is _weak_: `W/"<size>-<mtime>"`.
A filesystem's timestamps can be coarser than the time between two writes,
so two different bodies can share a size and an `st_mtime_ns`.
`If-Range` requires a strong comparison
([§13.1.5](https://www.rfc-editor.org/rfc/rfc9110#section-13.1.5)),
which a weak validator always fails.
A resumed download therefore starts over
instead of joining bytes from two versions of the file.
If you hold something better, such as a stored content hash, pass it as `etag`.

### Serving bytes from somewhere else

To serve an object store, or bytes already in memory,
you supply the bytes and reuse the rest.
`describing` builds two sets of headers:
the ones a `200` states, and the ones a `304` repeats.
`start_for` turns a `Selection` into the `ResponseStart` that announces it.
`no_body` is the event stream for a response that carries no bytes.

```python
described, revalidation = describing(
    headers=(),
    content_type=b"application/json",
    coding=None,
    etag=etag,
    modified=modified,
)
selection = selection_for(
    size=size,
    method=scope.method,
    request_headers=scope.headers,
    etag=etag,
    last_modified=modified,
)
start = start_for(selection, size, described, revalidation)
```

### Only single ranges are honored

If a request names several ranges, `selection_for` returns the whole
representation.
§14 permits a server to ignore a `Range` it doesn't want to honor,
so this is conformant.

Honoring them would need a `multipart/byteranges` body,
which is most of the implementation cost for a request almost nothing sends.
Two denial-of-service vulnerabilities came from that feature:
[CVE-2011-3192](https://httpd.apache.org/security/CVE-2011-3192.txt),
where Apache built one copy of the resource per range, and
[CVE-2025-62727](https://github.com/Kludex/starlette/security/advisories/GHSA-7f5h-v6xp-fcq8),
where Starlette merged ranges in quadratic time.
Here the check looks for a comma and splits nothing,
so a header naming a hundred thousand ranges costs one linear scan
and allocates nothing.

## Serving a tree of assets

To serve a directory, walk it once with `inventory(root)`,
which returns an `Inventory`: a mapping from request key to `Asset`.
Then respond to each request with `serve_asset(scope, assets, key)`,
where the key is whatever your routing has left of the path:

```python
from collections.abc import AsyncIterator
from contextlib import nullcontext
from pathlib import Path

from without_streams import Stream
from without_asgi import (
    HttpHandler,
    HttpScope,
    Inbound,
    Outbound,
    inventory,
    make_asgi_app,
    serve_asset,
)

PREFIX = "/assets/"
ASSETS = inventory(Path("dist"))


def serve(state: None, scope: HttpScope) -> HttpHandler:
    key = scope.path.removeprefix(PREFIX)

    async def handler(inputs: Stream[Inbound]) -> AsyncIterator[Outbound]:
        async for event in await serve_asset(scope, ASSETS, key):
            yield event

    return handler


app = make_asgi_app(nullcontext, http=serve)
```

That app responds with:

- a `200` carrying the media type, validators, and `cache-control`
  that the walk computed
- a `304` to an `If-None-Match` holding the tag it sent earlier
- a `206` with a `Content-Range` to a `Range`
- the gzip variant, with its own strong tag, to a client that accepts gzip

The handler never reads `inputs`, since a request for an asset has no body.
The parameter is there because a handler is a `Processor`.

`serve_asset` settles everything it can when awaited,
before it produces any event.
That covers the content negotiation, the conditional and range decision,
and the `stat` that checks the recorded size.
A `304`, a `416`, a `404`, or an `AssetChanged` error
therefore happens while nothing has been sent.

### Where to build the inventory

Build the inventory once, when you assemble the app, and never per request.
The walk blocks, because it reads and hashes every file.

- **At import, as above.**
  This app sets nothing up at startup, so `nullcontext` is its lifespan
  and the router ignores the state.
- **In an app factory.**
  The code is the same, with `ASSETS` captured by a closure.
- **In a lifespan, if the app already has one.**
  The event loop is running by then,
  so run the walk through `asyncio.to_thread`.
  `make_asgi_app` passes the inventory to the router for each connection.
  Choose this when a running process should swap in a fresh inventory,
  since building and discarding it then follow the app's own startup and shutdown.

```python
@asynccontextmanager
async def lifespan() -> AsyncIterator[Inventory]:
    yield await asyncio.to_thread(inventory, Path("dist"))


def serve(assets: Inventory, scope: HttpScope) -> HttpHandler:
    # Exactly as above, closing over `assets` rather than the module-level name.
    ...


app = make_asgi_app(lifespan, http=serve)
```

### Restricting the method

`serve_asset` doesn't reject any method, since that is routing work.
A method other than `GET` or `HEAD` skips the conditional and range rules
and gets the whole asset, so a `POST` to the router above gets the file.

[`without-web`](../without-web/index.md#static-files)'s
`static_files(prefix, assets)` is the same router as a `Route`
bound to `GET` and `HEAD`.
It adds the prefix match, and lets `url_for` build an asset's URL.

### There is no directory traversal

An inventory never builds a filesystem path from a request.
The key only selects among values computed at startup.
A `..`, a decoded `%2F` or `%00`, an absolute path, a drive letter,
or a Windows device name is a key that isn't in the mapping,
so it gets the `not_found` response like any other unknown key.

Static file serving usually does build a path from the request,
and then has to prove that the path stayed inside the root.
That proof has gone wrong repeatedly:

- [CVE-2023-29159](https://github.com/Kludex/starlette/security/advisories/GHSA-v5gw-mw7f-84px):
  `os.path.commonprefix` compared characters rather than path components,
  so `/static/../static1.txt` read as inside the root.
- [CVE-2024-23334](https://github.com/aio-libs/aiohttp/security/advisories/GHSA-5h86-8mv2-jq9f):
  a `follow_symlinks` flag skipped the containment check,
  so `../../../etc/passwd` worked with no symlink present.
- [Werkzeug #1589](https://github.com/pallets/werkzeug/issues/1589):
  `/static/c:/windows/win.ini` escaped on Windows with no `..` in it,
  because joining paths discards the base when the second part is absolute.
- [CVE-2025-66221](https://explore.alas.aws.amazon.com/CVE-2025-66221.html) and
  [CVE-2026-21860](https://advisories.gitlab.com/pkg/pypi/werkzeug/CVE-2026-21860/):
  Windows reserved device names (`CON`, then `CON.txt`)
  opened successfully and hung on read.
  The second is the incomplete fix for the first.

An inventory has no such proof to get wrong.
It makes the decisions that remain once, at startup,
over a tree the operator assembled.

### What the walk admits

The walk admits only regular files.
It raises an error where leaving something out would otherwise go unnoticed:

- **A file that resolves outside the root.**
  The error names both ends.
  No flag relaxes this, because such a flag was aiohttp's vulnerability.
- **A symlink whose target is missing.**
- **A symlinked directory.**
  Following it could loop forever,
  and skipping it would leave out every asset beneath it.
  `Path.walk` lists it among the filenames,
  so without this check it would be dropped along with fifos and sockets.
- **A directory that cannot be read.**
  `Path.walk` ignores a failed `scandir` by default.
  The app would start cleanly, and those assets would be `404`s in production.

A directory has no key, so a request for one is a `404`.
There are no directory listings, and no option to turn them on.

### Index files and the trailing slash

If you pass `index="index.html"`,
a directory's key becomes an alias for the index file inside it.
The inventory registers both spellings, `"guide"` and `"guide/"`,
because routers normalize paths differently.
`without-web`'s `split_path` strips a trailing slash,
so `/guide/` arrives as `"guide"`.
A handler that only slices off a prefix keeps it,
so the same URL arrives as `"guide/"`.
With one spelling registered, one of those routers would get a `404`.

A request for `/guide/` gets the document.
A request for `/guide` gets a `302` to `/guide/`.
If it got the document, the browser would resolve
every relative link in the page against `/` instead of `/guide/`.
[WhiteNoise](https://whitenoise.readthedocs.io/) redirects for the same reason.

The redirect depends on what an inventory doesn't know,
which is the prefix it was mounted under:

- The `Location` is relative: the final path segment plus a slash.
- The status is `302` rather than `301`,
  because the target's URL isn't the inventory's to make permanent.
- The query string is copied across.
  A relative reference without a query doesn't inherit the original one
  ([RFC 3986 §5.2.2](https://www.rfc-editor.org/rfc/rfc3986#section-5.2.2)),
  so a search URL would otherwise land on the page without its search.

### Response headers

`headers` are prepended to every asset's response.
Both a `200` and a `304` carry them,
because a browser that reads the response back from its cache
needs a policy header too.
They default to `STATIC_ASSET_HEADERS`,
which is `cache-control: public, no-cache`
plus `x-content-type-options: nosniff`.

#### Choosing a caching policy

The choice turns on one question about the tree:
does a changed file get a changed URL?
If your build puts a content hash in each filename, it does,
and clients never need to check for a new version.
Otherwise clients need a way to learn that the bytes changed.

| Policy | Stale window after a change | Requests per asset per load | Use it when |
|---|---|---|---|
| `REVALIDATE_CACHE_CONTROL` (`public, no-cache`), the default | none | one conditional request | Any tree. It is correct whatever the filenames look like. |
| `IMMUTABLE_CACHE_CONTROL` (`public, max-age=31536000, immutable`) | up to a year, and you can't recall it | none until the URL changes | Filenames carry a content hash (`app.a1b2c3d4.css`), so a change _is_ a new URL. |
| `public, max-age=N` | up to `N` seconds | none for `N` seconds, then one conditional | You can name a stale window you are willing to serve. |
| No `cache-control` at all (`headers=()`, or `headers.remove`) | unspecified | the recipient's choice | Something in front (a CDN, a reverse proxy) owns the caching policy. |

The default, `no-cache`, stores the response and revalidates before every reuse.
Revalidation is cheap here,
because an inventory sends a `304` from memory without a system call.

!!! warning

    `immutable` tells a browser not to send even the conditional request
    that a `304` would answer.
    On a filename that doesn't change with its contents,
    every browser that saw the old copy keeps it for up to a year.
    You have no way to reach those clients, so your fix never arrives.

Sending no `cache-control` doesn't turn caching off.
The recipient applies _heuristic_ freshness
([RFC 9111 §4.2.2](https://www.rfc-editor.org/rfc/rfc9111#section-4.2.2)),
and derives a stale window from `Last-Modified` that nobody chose.
Prefer stating a policy.

#### Configuring them

Edit the exported default with the `without_asgi.headers` helpers:

```python
from without_asgi import IMMUTABLE_CACHE_CONTROL, STATIC_ASSET_HEADERS, headers, inventory

# Opt into never revalidating, for a fingerprinted tree.
inventory(root, headers=headers.replace(STATIC_ASSET_HEADERS, b"cache-control", IMMUTABLE_CACHE_CONTROL))

# A bounded staleness window instead.
inventory(root, headers=headers.replace(STATIC_ASSET_HEADERS, b"cache-control", b"public, max-age=300"))

# Add a policy header, keeping the defaults.
inventory(root, headers=headers.add(STATIC_ASSET_HEADERS, b"cross-origin-resource-policy", b"same-origin"))

# Say nothing about caching, leaving it to whatever is in front.
inventory(root, headers=headers.remove(STATIC_ASSET_HEADERS, b"cache-control"))

# Start from nothing at all.
inventory(root, headers=())
```

`serve_file` takes the same `headers` argument but defaults to `()`.
It has no inventory behind it,
so it can't promise that the file stays unchanged while the app runs,
which the caching defaults rely on.

### The assumption, and how it is checked

Nothing may write into the tree while the app is running.
The inventory doesn't check file permissions,
because they would look like enforcement without providing any:
modes change, root ignores them, and container filesystems get remounted.

`serve_asset` detects a violation where it would do damage.
Before it sends the file's own bytes, it runs a `stat`.
If the size differs from the inventory's, it raises `AssetChanged`
before anything has been sent.
The response would otherwise carry a length and a validator
that describe different bytes.

An inventory is a value.
A development server that should pick up edits builds a new one and swaps it in,
on a timer or from a file watcher, outside the request path.

### Validators

`etag_for` chooses how each asset's `ETag` is computed:

- `content_hash`, the default, is a digest of the bytes.
  It stays the same when a rebuild rewrites an unchanged file,
  so clients don't download that file again.
  It is also identical across replicas and machines.
- `size_and_mtime` uses only the `stat`,
  for a tree too large to read at startup.
  It is correct only if nothing writes into the tree.
- Your own function returns the opaque token.
  The inventory adds the quotes and rejects a token with illegal characters,
  so you can't produce a malformed validator.

Neither built-in includes the file's inode number, `st_ino`.
That would leak a filesystem detail into every response,
as Apache's `FileETag` default did in
[CVE-2003-1418](https://www.tenable.com/plugins/nessus/88098).

### Pre-compression

For each asset whose media type is worth compressing,
the inventory holds one variant per coding in `encodings`.
It looks first for a **sidecar**: a compressed copy that your build wrote
beside the asset, such as `app.css.br`, `app.css.gz`, or `app.css.zst`.
nginx's `brotli_static` and WhiteNoise use the same names.
If a sidecar is missing, or older than its asset,
the inventory compresses the asset in memory.
It drops a variant that comes out no smaller than the original.

Write the sidecars in your build.
Bytes that are compressed once and served many times deserve a slow, high level,
and brotli at quality 11 runs at roughly a megabyte a second.
At startup every replica would pay that again,
so the inventory logs a `WARNING` naming the assets it compressed itself.
`sidecar_suffix(coding)` returns the suffix it looks for,
so a build can use the same names, as
[`without-site`'s `with_precompressed`](../without-site/index.md#precompressing-for-the-host)
does.

Holding the encoded bytes makes a `Range` over a compressed asset work.
The range is a slice of those bytes,
and `Content-Range` names offsets into what is being sent.
The `compress` middleware has to skip every `206`,
because it can't restate a `Content-Range` computed over unencoded bytes.

The inventory uses `DEFAULT_COMPRESSORS`
rather than the [padded table](#compression-and-secrets)
for responses that carry credentials.
The BREACH attack needs a response that both reflects an attacker's input
and carries a secret, and a stylesheet does neither.

#### Each coding has its own validator

Each variant gets its own strong `ETag`.
If they shared one, a client holding the gzip copy could send `If-None-Match`,
receive a `304` about a different representation,
and go on using the wrong bytes.

`Vary: Accept-Encoding` goes only on assets that have variants.
On an image that is already compressed,
it would split every downstream cache entry for no benefit.

#### Why a `304` repeats the content type

A `304` from an inventory repeats the `Content-Type`
and the variant's `Content-Encoding`.
RFC 9110 §15.4.5 requires only the validators and a few other fields,
and allows more.

The extra fields are for a [`compress`](#negotiated-response-compression)
middleware wrapped around the app.
Without them, `compress` can't tell whether the `304` is about a representation
it would have encoded itself.
It would then weaken a validator that is still exactly true of the stored bytes.
The client's next `If-Range` needs a strong comparison,
so the client would download the whole asset again.
The `Content-Encoding` settles the question for a variant.
The `Content-Type` settles it for an asset that has no variants,
such as a PNG, a font, or a video.

#### Which files count as sidecars

A sidecar is a variant of its asset, so it gets no URL of its own.
Two rules decide what is one:

- **The asset beside it must be one the inventory compresses.**
  If you publish `data.tar.gz` beside `data.tar`, both keep their URLs,
  because a tar is not a type the inventory compresses.
  `data.tar.gz` is then an ordinary asset,
  sent as `application/x-tar` with `Content-Encoding: gzip`.
  If it counted as a sidecar, it would be a `404`.
- **The suffixes `.gz`, `.zst`, and `.br` always count,**
  even for a coding missing from `encodings`,
  and so do the suffixes of any codings you add.
  If only the configured codings counted, removing brotli
  would publish `app.css.br` at a guessable URL,
  as brotli bytes labelled `text/css` with no `Content-Encoding`.
  With `encodings={}`, every sidecar in the tree would be published that way.
  WhiteNoise's `is_compressed_variant` tests a fixed `(".gz", ".br")`
  for this reason.

A file whose own suffixes name a coding (`logo.svgz`, `bundle.tar.gz`)
is already encoded.
The inventory sends it with that `Content-Encoding`,
doesn't encode it again, and adds no `Vary`,
because it has a single representation.

## Negotiated response compression

`compress()` is an `HttpMiddleware` that reads the request's `accept-encoding`,
picks a content coding, and encodes the response body with it.
It is the counterpart of `without-http`'s client middleware `decompress()`.

It is middleware rather than a server feature,
because the decision needs the response's media type and the request's headers,
and nothing about the socket.
[No ASGI server implements it](../without-http/alternatives.md#operations)
for the same reason.

```python
from without_asgi.compression import compress
from without_asgi.routing import stack

middleware = stack(compress(), catching(recover))
```

### Choosing the codings

The `compressors` argument maps each coding to a function that makes
a compressor for it.
It defaults to `DEFAULT_COMPRESSORS`: brotli, zstd, and gzip.
`compress` negotiates over the mapping's keys,
so it never offers a coding it can't produce.

The mapping's order is the server's preference.
It decides between codings that the client weighted equally.
The default puts the best compression ratio first,
since a client only offers codings it can decode:

1. Brotli has a built-in text dictionary,
   which wins on the HTML and JSON that most responses are.
2. Zstd is the cheapest of the three to encode and decode,
   but fewer clients support it.
3. Every client understands gzip.

Brotli is a required dependency rather than an extra.
The standard library has no brotli, and Google's bindings are the implementation,
so an extra would add an installation step without offering a real choice
(see [the philosophy on dependencies](../philosophy.md#a-dependency-is-a-choice-so-take-only-the-ones-that-arent)).

Its quality defaults to `DYNAMIC_BROTLI_QUALITY` (5), not the bindings' 11,
because `compress` encodes a response on every request.
At response sizes, 11 costs much more CPU and gains nothing.
On a 2 KB JSON body and a 2.7 KB HTML one, quality 5 matched or beat 11,
whose wider search has little to find in a few kilobytes.

To raise it for large bodies, or to add a coding, extend the table:

```python
from without_asgi.compression import DEFAULT_COMPRESSORS, brotli_compressor, compress

compress(DEFAULT_COMPRESSORS | {b"br": lambda: brotli_compressor(11)})
```

### What the client can ask for

`negotiate_coding(accept_encoding, available)` picks the coding.
It is a pure function of the header and the codings the server has,
and implements all of
[RFC 9110 §12.5.3](https://www.rfc-editor.org/rfc/rfc9110#section-12.5.3):

- The highest non-zero weight wins.
- `q=0` excludes a coding.
  A client writing `gzip;q=0` is refusing gzip,
  and a server that only searches for the word would send it anyway.
- `*` matches every coding the header doesn't name.
- If `identity` outranks every available coding,
  by name or through a wildcard, the response is not encoded.

In two cases the RFC allows more than one response, and the function picks one:

- **A request with no `accept-encoding` gets an unencoded response,**
  although the RFC permits any coding.
  A client that never mentions the header is more likely not to decode at all.
  An unwanted coding breaks the response, and a missed one only makes it larger.
  A header that is present but _empty_ is a different request,
  and does ask for identity.
- **A request that refuses identity, and accepts nothing the server has,
  still gets identity** rather than a `406`.
  Failing a request over a preference helps nobody.

### What gets compressed

`compress` first decides whether a response is a **candidate**,
from the response alone.
Three things rule a response out:

- **Its status is `204`, `304`, or `206`.**
  The first two have no content.
  A `206` has bytes, but they are a range of the unencoded body,
  and its `content-range` names offsets into that body.
  If `compress` encoded the range, the field would describe bytes
  the client doesn't hold,
  and a client joining several ranges would put them at the wrong offsets.
- **It already has a `content-encoding`.**
- **Its media type isn't worth the CPU.**
  `is_compressible` decides this, from an allowlist like nginx's `gzip_types`:
  `text/*`, the structured suffixes `+json`, `+json-seq`, `+xml`, and `+yaml`,
  and a short list of others.
  An unrecognized type gives a larger response,
  not cycles spent compressing a JPEG again.
  To decide differently, pass your own function as `compressible`.

`is_compressible` excludes `text/event-stream`, although it starts with `text/`.
An event stream stays open for as long as the client does,
and each event is encoded with reference to the events before it.
An attacker who can inject one event can then read the length of the next.
That is the [BREACH attack](#compression-and-secrets),
with unlimited samples on a connection that never has to be reopened.
Other streamed responses are exposed too;
[Compression and secrets](#streamed-responses-are-more-exposed) covers them.

### What happens to the caching headers

#### `Vary`

Every candidate gets `Vary: Accept-Encoding`,
whether or not this client got an encoded body.
Any shared cache has to key on the header that decides the response.
A response that isn't a candidate gets no `Vary`,
because nothing about it varies.

#### `ETag`

If the app set a strong `etag`, encoding the body weakens it to `W/`.
[RFC 9110 §8.8.1](https://www.rfc-editor.org/rfc/rfc9110#section-8.8.1)
defines a strong validator as one that changes whenever the content does,
and the content has changed.
The encoded and unencoded bodies still mean the same thing,
so a conditional request, which compares weakly, still matches.
A range request needs a strong comparison, and correctly stops matching.

#### A `304`

A `304` has no body to encode, but its headers matter.
A cache copies them onto the stored `200` that the `304` revalidates
([RFC 9111 §4.3.4](https://www.rfc-editor.org/rfc/rfc9111#section-4.3.4)).
`compress` therefore has to work out which `200` that was.

If the `304` says, `compress` believes it.
A `304` that carries its own `content-encoding`,
or a `content-type` that isn't compressible,
is about a body `compress` would never have encoded.
`compress` leaves it exactly as it arrived.
Weakening its validator would turn every later range request
for, say, a stored `video/mp4` into a full download.

Most `304`s don't say,
because [RFC 9110 §15.4.5](https://www.rfc-editor.org/rfc/rfc9110#section-15.4.5)
doesn't ask for a `content-type`.
`compress` then assumes that the `200` was a candidate, and adds `Vary`,
which a shared cache uses to find the stored variant to update.
If that is wrong, a cache shares a little less.
The opposite mistake could give a client an encoding it can't read.

What else changes depends on the client:

- **If its `accept-encoding` negotiates a coding,**
  the cache holds the encoded variant, so `compress` weakens the `304`'s `etag`.
  A strong tag would let a later `If-Range` match,
  and the resulting unencoded `206` would be joined to an encoded body.
  `compress` also removes any `content-length`.
  [§8.6](https://www.rfc-editor.org/rfc/rfc9110#section-8.6) permits one
  only where it equals the `200`'s,
  and the app stated the size of the unencoded body.
- **If it negotiates nothing,** it holds the unencoded body.
  Its validator and length stay as the app wrote them.

`compress` doesn't use a `304`'s `content-length` as evidence
of whether the stored body was encoded.
A small size would prove that it wasn't only when `weigh_undeclared_bodies`
is on, since otherwise a small streamed body can be encoded.
All it would gain is a strong validator on a body too small
for anyone to request a range of.

### How big is big enough

Below some size, gzip's framing costs more than compression saves.
`minimum_size` sets that floor, 500 bytes by default.
How `compress` applies it depends on what it knows about the body:

| The response | How `compress` decides |
|---|---|
| declares a `content-length` | from the header, before reading any body |
| ends within the events read so far | from the body's actual size |
| is still being produced, with no declared length | by `weigh_undeclared_bodies` |

In the second case the encoded response gets an exact `content-length`.
The exception is a response that announced trailers over HTTP/1.x,
which carries trailers only in the chunked coding, so a length would strand them.
HTTP/2 and HTTP/3 send trailers in a second HEADERS frame,
and there the length stays.

An empty body is never encoded, however low the floor.
Encoding nothing produces only framing,
and the headers would then state that framing's length.
A `HEAD` response shows the harm: its body is empty,
but its `content-length` describes the body that a `GET` would get.

#### Bodies with no declared length

For the third case the only choices are to hold bytes or not to,
and the app has to choose:

- **`weigh_undeclared_bodies=False`, the default, doesn't hold.**
  `compress` commits to encoding on the first non-empty chunk.
  It drops any `content-length`,
  and streams the rest through the compressor chunk by chunk.
  A body too small to benefit costs some extra framing bytes.
- **`weigh_undeclared_bodies=True` holds chunks**
  until `minimum_size` bytes have accumulated.
  A feed that produces a line a second delivers nothing
  for as many seconds as that takes.

To get both incremental delivery and the floor, declare a `content-length`.
`file_response` does this: it knows the file's size before it streams a chunk,
so a stylesheet that gzip would only enlarge goes out unencoded.

### What a committed stream demands of a codec

To deliver a streamed body as it is produced,
`compress` has to push each chunk out of the compressor.
Compressors don't do that on their own.
Given the small pieces of a streaming body,
zlib returns its 10-byte header and then nothing until the end,
and zstd returns nothing at all.
The client would get the correct body in one burst when the response ended.

`StreamingCompressor` is a `Compressor` that can also end a block
without ending the stream.
`gzip_compressor`, `zstd_compressor`, and `brotli_compressor` each return one.
If you put `zlib.compressobj` or `zstd.ZstdCompressor` in the table directly,
you get only a `Compressor`,
because both spell a block flush as a mode argument to `flush`.

With a plain `Compressor`, `compress` still encodes responses that arrive whole.
It sends streamed ones unencoded,
which costs bytes rather than incremental delivery.

#### Offloading part of a body

The `http.response.zerocopysend` and `http.response.pathsend` extensions
send bytes that `compress` never sees.
If the app offloads before any body event,
the response passes through unencoded.
`zerocopysend` can also follow body events that the app has already sent.
If the headers have already declared a `content-encoding` by then,
the response can't be completed:
appending unencoded bytes to an encoded stream gives a body nothing can decode.
`compress` raises `OffloadedBodyAfterEncoding`,
and the client sees a truncated response, which every transport signals as one.
If your app streams a prefix and then offloads the rest,
send the whole response through the offload instead.

#### Server push during a body

An app may send `http.response.push` at any time after the headers and
before the final body event.
A push can therefore arrive while `compress` is still holding the headers
to apply the floor.
`compress` holds the push too, and releases both in the order the app sent them.
A push has no effect on the encoding.

### How far back a stream can reach

A streamed response runs through one compressor,
which can encode a chunk as references to earlier ones.
It can reach back only as far as the codec's **window**:
2 MiB for zstd at its default level, and 4 MiB for brotli.

For most responses that is far more than the whole body.
It is too small for a stream that stays open and repeats something larger,
such as an event stream that sends a whole re-rendered page each time.
The previous page is outside the window,
so each message is compressed from scratch.

Widening the window fixes that.
On a 5.9 MB page sent twice through one compressor, the second copy cost:

| Codec | Default window | Widest window |
|---|---|---|
| zstd | 704 KB | 0.6 KB, at a `window_log` of 23 |
| brotli | 540 KB | 0.1 KB, at an `lgwin` of 24 |

```python
from compression import zstd

from without_asgi.compression import (
    DEFAULT_COMPRESSORS,
    MAX_ZSTD_WINDOW_LOG,
    brotli_compressor,
    compress,
    zstd_compressor,
)

# Annotated because the stdlib types `options` as `Mapping[int, int]`, whose keys are
# invariant; a literal written inline at the call needs no annotation.
zstd_window: dict[int, int] = {zstd.CompressionParameter.window_log: MAX_ZSTD_WINDOW_LOG}
compress(
    DEFAULT_COMPRESSORS
    | {
        b"br": lambda: brotli_compressor(lgwin=24),
        b"zstd": lambda: zstd_compressor(options=zstd_window),
    }
)
```

Zstd's `window_log` and brotli's `lgwin` are both base-2 logarithms.
The compressor functions take their codec's own constructor arguments
under the codec's own names, so its documentation covers each one.
The one renamed argument is zlib's `memLevel`, spelled `mem_level`.
The padded compressors and `without-http`'s request-side helpers
take the same arguments.

#### The widest window a client accepts

The client has no say in the window.
The encoder writes its size into the stream,
and the decoder either allocates that much or refuses the stream.
Each codec has its own limit:

- **Zstd: 8 MiB**, set for HTTP by
  [RFC 9659](https://www.rfc-editor.org/rfc/rfc9659).
  `zstd_compressor` raises an error if its configuration goes over.
  The standard library's decoder accepts wider windows,
  so your tests would pass and a browser would then fail.
  The check reads the window that zstd actually chose,
  because most ways past the limit never name one.
  Levels 20 to 22 pick 32 to 128 MiB,
  and long distance matching picks 128 MiB unless `window_log` caps it.
- **Brotli: an `lgwin` of 24**, which is the format's own limit.
  The bindings enforce it.
- **Gzip: 32 KiB**, because DEFLATE allows no more.
  Its `wbits` argument can only narrow the window,
  so a client that negotiates only gzip gets none of this benefit.

#### What a wide window costs

A compressor holds its memory for as long as it lives, and so does the decoder.
For a response that arrives whole, that is one encode.
For a stream that stays open, it is the whole connection,
multiplied by every open connection.
Each browser tab holds a decoder of about the window's size.
After three 5.9 MB renders, one compressor held about:

| Codec | Default window | Widest window |
|---|---|---|
| zstd | 3 MiB | 9 MiB |
| brotli | 17 MiB | 23 MiB |

The defaults stay small for this reason.

To compress an event stream at all, you also need a `compressible`
that accepts `text/event-stream`.
Read [Compression and secrets](#compression-and-secrets) before passing one.

### Compression and secrets

Suppose a page contains a secret, such as a CSRF token or a session identifier,
and also reflects text that an attacker controls.
When the attacker's text matches part of the secret,
the page compresses better.
The attacker can then learn the secret from the response's length alone.
This is the [BREACH attack](https://www.breachattack.com/).

It affects every coding in the default table,
because each one shrinks repeated text.
On a page that reflected a guess 50 times beside a token,
gzip narrowed the next character to two candidates,
and brotli identified it.
Brotli leaks fastest, since the wider window and built-in dictionary
that make it compress best also make it match best.

#### Padding the length

On routes where secrets and reflected input meet, use `PADDED_COMPRESSORS`:

```python
from without_asgi.compression import PADDED_COMPRESSORS, compress

sensitive = mount("/account", compress(PADDED_COMPRESSORS))
```

This is [Heal The Breach](https://ieeexplore.ieee.org/document/9754554)
(Palacios et al., IEEE Access 2022), which Django adopted in 4.2.
Each response carries a random-length run of bytes
in a part of the format that decoders ignore.
The length no longer depends on the content alone,
so an attacker has to average many responses to learn anything.
The paper puts the slowdown at roughly 500x for up to 10 random bytes,
and 500,000x for up to 100.
`MAX_RANDOM_BYTES` is 100, as it is in Django,
and costs about 50 bytes per response.

Each format needs its own place to put the padding:

- **Gzip** has an optional filename field after its fixed header
  ([RFC 1952 §2.3.1](https://www.rfc-editor.org/rfc/rfc1952#section-2.3.1)).
- **Zstd** has skippable frames
  ([RFC 8878 §3.1.2](https://www.rfc-editor.org/rfc/rfc8878#section-3.1.2)).
  The padding goes after the data,
  because a decoder may stop at the end of the first frame.
  The standard library's `ZstdDecompressor` does,
  and with the padding first it would return an empty body
  and leave the real one in `unused_data`.
- **Brotli** has nowhere to put it.
  Its bindings expose no metadata block, and don't support concatenated streams.

`PADDED_COMPRESSORS` therefore leaves brotli out.
Including it unpadded would break the table's promise
on the coding that browsers pick first.

Padding raises the number of samples an attack needs, and doesn't stop the leak.
You still have to know which responses reflect input beside credentials.
Mount the padded table on those routes,
with `without-web`'s `mount` for a prefix or `with_middleware` for one route,
and keep `DEFAULT_COMPRESSORS` elsewhere.

#### Streamed responses are more exposed

`compress` ends a block for each chunk of a streamed response,
so an attacker can see each chunk's length.
The length of the chunk holding the secret
reveals more than the length of the whole response does.
Padding doesn't help,
because one random run covers the whole response and none of its later chunks.

`is_compressible` excludes `text/event-stream` for this reason,
but the cause is the streaming and not the media type.
A streamed `text/html` page, where a CSRF token most often sits,
is exposed in the same way, and so is an `application/x-ndjson` feed.
An event stream is worse only in that it stays open to be sampled.

If a streamed response mixes a secret with reflected input,
keep `compress` off that route,
or pass a `compressible` that rejects its media type.

## The codec runs both directions

The sections above cover the _app's_ side of ASGI:
the `parse_*` functions read the dicts a server sends,
and `encode_outbound` and `encode_lifespan_reply` write the ones it expects.
If you are writing a server that runs ASGI apps,
you need the opposite functions, and this package has those too:

| To do this | A server calls |
|---|---|
| build the scope dict an app expects | `encode_scope`, `encode_http_scope`, `encode_websocket_scope` |
| build the dicts an app's `receive` returns | `encode_inbound`, `encode_websocket_inbound`, `encode_lifespan_event` |
| parse the dicts an app passes to `send` | `parse_outbound`, `parse_websocket_outbound`, `parse_lifespan_reply` |

A server can then work in typed values and never handle a raw dict itself.
[`without-http`](../without-http/index.md) is one:
it is built on `h11`, `h2`, and `wsproto`,
and uses these functions to run any ASGI app,
whether or not `make_asgi_app` built it.
