# Testing

This page is about testing code that handles HTTP requests, or code that sends them,
without opening a socket.
It covers the three clients in `without_http.testing`,
how much of the stack each one runs,
and how to use them with other test tools.
For the client interface itself, see the [guide](index.md#client).

## Choose a client

Everything that responds to a request is a `Client`,
so a test can use any of them without other changes.
What you choose is how much real code runs underneath:

```mermaid
flowchart TB
    caller["request(client, method, url)"]

    caller --> mocked
    caller --> inmemory
    caller --> looped
    caller --> networked

    subgraph mocked["mock_client"]
        direction TB
        m1["your handler:<br>ClientRequest to ClientResponse"]
    end

    subgraph inmemory["asgi_client"]
        direction TB
        a1["HttpScope + receive/send"] --> a2["ASGI app"]
    end

    subgraph looped["loopback_client"]
        direction TB
        l1["ConnectionPool:<br>h11 / h2 encode"] --> l2["pipe():<br>in-memory duplex"]
        l2 --> l3["_serve_connection:<br>h11 / h2 decode"] --> l4["ASGI app"]
    end

    subgraph networked["ConnectionPool (production)"]
        direction TB
        p1["h11 / h2 encode"] --> p2(["kernel socket"])
        p2 --> p3["serving(): accept, decode"] --> p4["ASGI app"]
    end
```

Choose the simplest one that covers what your test is about:

- **`mock_client`** when you're testing code that _sends_ requests.
- **`asgi_client`** when you're testing how an app behaves.
- **`loopback_client`** when you're testing anything about the wire protocol.
- **A real `serving()` and `ConnectionPool`** when you're testing the socket itself.

| | reaches an app | HTTP framing | connection reuse | TLS | socket |
|---|---|---|---|---|---|
| `mock_client` | no | no | no | no | no |
| `asgi_client` | yes | no | no | no | no |
| `loopback_client` | yes | yes | yes | no | no |
| `ConnectionPool` | yes | yes | yes | yes | yes |

The first three open no socket, bind no port, and hold no file descriptor,
so tests can run in parallel without competing for ports.

URLs are absolute for every client, as they are for a `ConnectionPool`.
To write `"/items"` instead, add the `base_url("http://testserver")` middleware.

## `mock_client`: answer without an app

To test code that sends requests,
give it a client that responds from a function:

```python
from without_http import ClientRequest, ClientResponse
from without_http.testing import mock_client, respond


def answer(request: ClientRequest) -> ClientResponse:
    if request.url == "https://api.test/rates":
        return respond(200, body=b'{"usd": 1.0}')
    raise AssertionError(f"unexpected request to {request.url}")


report = await summarize(mock_client(answer))
```

Raise on a request you didn't expect, as this handler does.
An unplanned call then fails where it happens.

`respond(...)` builds the `ClientResponse`.
Call it _inside_ the handler.
A response body can be read only once,
so one response can't serve two requests.

A mock is an ordinary client, so you can wrap it in middleware.
Use the same middleware as in production, and the test covers that too:

```python
jar = CookieJar()
client = stack(follow_redirects(), cookies(jar))(mock_client(answer))
```

## `asgi_client`: drive an app with no wire

```python
from without_http import request
from without_http.testing import asgi_client

async with asgi_client(app) as client:
    async with request(client, "GET", "http://testserver/items") as (head, body):
        assert head.status == 200
        assert await body.read() == b"[]"
```

For each request, `asgi_client` builds an `HttpScope`
and calls `app(scope, receive, send)` in its own task.
The app's `receive` and `send` pass values to and from the test:

```mermaid
sequenceDiagram
    participant T as test
    participant C as asgi_client
    participant A as ASGI app

    T->>C: request(client, "POST", url, body=...)
    C->>A: app(scope, receive, send) as a task
    A->>C: await receive()
    C-->>A: http.request {body, more_body}
    A->>C: send http.response.start
    C-->>T: ClientResponse(head, body) returns here
    A->>C: send http.response.body (one-slot queue)
    T->>C: async for chunk in body
    C-->>T: chunk
    A->>C: send http.response.body {more_body: false}
    C-->>T: stream ends
```

Three features set this apart from a client that buffers the response:

- **The response streams.**
  The client returns the head as soon as the app sends `http.response.start`.
  Body chunks go through a queue that holds one item.
  An app that gets ahead of a slow reader waits in `send`, as it would on a socket.
  Handlers that long-poll,
  or that read the request while they write the response,
  behave as they would on the network.
- **The lifespan runs.**
  `asgi_client` runs the app's lifespan the same way the server does.
  State created at startup is ready before the first request
  and is cleaned up after the last.
- **Trailers arrive.**
  The scope advertises the `http.response.trailers` extension,
  so an app that uses it sends trailers here.
  `read_with_trailers` returns them.
  As the extension specifies, trailers come after the final body event,
  and the last block of them ends the response.

`asgi_client` advertises no other extension.
Server push, zero-copy send, and path send hand work to a kernel or a proxy,
and here there is neither.
An app that sends one of their events gets an error, as it does from the server.

If the app raises, the exception reaches your test instead of becoming a `500`.
There is no server to convert it, and hiding it would hide the bug.
To test the `500` itself, use `loopback_client`.

## `loopback_client`: the real wire, no socket

```python
from without_http.testing import loopback_client

async with loopback_client(app) as client:  # or loopback_client(app, http2=True)
    async with request(client, "GET", "http://testserver/boom") as (head, body):
        assert head.status == 500  # the server's own isolation
```

`loopback_client` runs the same client and server code as production.
A `ConnectionPool` encodes the request,
and the server's own connection loop decodes it and calls the app.
The bytes go through an in-memory `pipe()` instead of the kernel:

```mermaid
flowchart TB
    subgraph client["client side"]
        direction LR
        REQ["ClientRequest"] --> ENC["ConnectionPool:<br>h11 / h2 encode"]
        DEC2["h11 / h2 decode"] --> RES["ClientResponse"]
    end

    subgraph thepipe["pipe(): two cross-wired StreamReaders"]
        direction LR
        UP["client writer feeds<br>the server's reader"]
        DOWN["server writer feeds<br>the client's reader"]
    end

    subgraph server["server side"]
        direction LR
        DEC["h11 / h2 decode"] --> APP["_serve_connection:<br>ASGI app"] --> ENC2["h11 / h2 encode"]
    end

    ENC -->|"request bytes"| UP
    UP --> DEC
    ENC2 -->|"response bytes"| DOWN
    DOWN --> DEC2
```

It covers what `asgi_client` skips:

- framing and chunking
- keep-alive and connection reuse
- HTTP/2, with `http2=True`, which selects it by prior knowledge
- early responses, such as a `413` or a redirect during an upload
- the server's `500` for a handler that raises

It accepts the server's per-connection
[resource bounds](index.md#resource-bounds), with the same defaults.

### What only a real socket can test

- **TLS.**
  An in-memory connection has no handshake.
  An `https` URL raises an error rather than falling back to cleartext.
- **Abrupt closes.**
  There is no `RST`,
  so a test can't tell an orderly close from a reset.
- **Accepting connections.**
  There is no backlog, no bind, and no "address in use" error.

For any of these, use `serving()` and a real socket.

### How `pipe()` behaves

`pipe()` returns two connected `(reader, writer)` pairs.
It behaves like a connection, not only like a buffer:

- **Backpressure.**
  When one side's read buffer fills,
  the other side's `drain()` waits, as it would on a socket.
- **Half-close.**
  `write_eof` tells the peer that this side has finished sending.
  The peer can still send its response.
- **Full close.**
  `close` ends both directions.
  It also ends this side's reader and discards what the peer writes afterward.
- **Writes after a close.**
  The pipe discards them without an error.
  A socket does the same and reports the failure on the next read.
  This lets a test reproduce the race
  where a pooled connection closes just after the pool checks it.

### `served_pipe`: the server, with the bytes left to you

A protocol test needs to send bytes that a real client wouldn't:
a malformed request line, an illegal HTTP/2 frame,
or a flood of `RST_STREAM` frames.
`served_pipe` runs the server and gives you the client's end of the connection:

```python
async with served_pipe(app, max_stream_resets=2) as (reader, writer):
    writer.write(b"!!! not a valid request line !!!\r\n\r\n")
    await writer.drain()
    assert (await reader.readline()).startswith(b"HTTP/1.1 400")
```

It runs the app's lifespan and cancels the connection on exit, as `serving` does.
A test can therefore check what a shutdown does to an unfinished request.

The server reports `SERVER_ADDRESS` as its own address.
Use `AUTHORITY` where your bytes need the matching `host:port`,
in a `Host` header or in `:authority`.

## A client finishing is not the app finishing

A response is complete when its last body event is sent.
The handler that sent it may still have work to do.
`file_response`, for example, reads each chunk on a worker thread,
so its stream ends one thread hop after the last chunk.
By then the client has every byte and has returned.

This matters at the end of a test.
Leaving the client's block closes its connections
and cancels anything still running on them, as `serving()` does at shutdown.
If a test checks something that the handler does _after_ its last event,
such as a cleanup, a metric, or a write,
make it wait for a signal from the handler:

```python
drained = asyncio.Event()  # set by the handler after its stream ends

async with loopback_client(app(drained)) as client:
    async with request(client, "GET", "http://testserver/download") as (head, body):
        assert await body.read() == payload
    await drained.wait()
```

Don't rely on a sleep, or on a faster or slower client.
Those change how often the race is lost, not whether it exists.

## Interoperating

These clients drive any ASGI app, and other ASGI test tools drive a `without` app:

```mermaid
flowchart LR
    subgraph ours["without_http.testing"]
        AC["asgi_client"]
        LC["loopback_client"]
    end
    subgraph theirs["ecosystem test tools"]
        HX["httpx.ASGITransport"]
        TC["starlette.TestClient"]
    end

    AC --> FA["FastAPI / Starlette app"]
    LC --> FA
    HX --> WA["without app"]
    TC --> WA
```

`asgi_client` and `loopback_client` can test a FastAPI or Starlette app.
In the other direction, `httpx.ASGITransport`
and Starlette's `TestClient` can test a `without` app.
Tests in `packages/integration` check both directions.

Those two tools leave out things that `asgi_client` does:

- **`httpx.ASGITransport` doesn't run the lifespan.**
  If your app creates state at startup, wrap it in `run_lifespan`, as shown below.
- **Both buffer the whole response.**
  They return nothing until the app has finished,
  so they can't test streaming or duplex handlers.

```python
app = make_asgi_app(lifespan, http=router.dispatch)
async with run_lifespan(app), httpx.AsyncClient(transport=httpx.ASGITransport(app)) as client:
    ...
```

`TestClient` does run the lifespan.
It also runs the app in a background thread,
so a _synchronous_ test can use it.
`asgi_client` works only in async tests.

## Reference

`without_http` doesn't re-export this module.
Import from it directly, as in `from without_http.testing import asgi_client`.
A production import of `without_http` never loads it.

::: without_http.testing
