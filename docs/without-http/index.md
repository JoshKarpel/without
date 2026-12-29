# without-http

`without-http` is an ASGI server and an HTTP client,
both built on `asyncio`.
The server owns the socket and the HTTP wire protocol,
and it drives any ASGI app by calling `app(scope, receive, send)`.
[`without-asgi`](../without-asgi/index.md) covers the other half of that interface:
it turns a server's `receive` and `send` into typed streams for an app to use.
The [`without_http` API reference](../without-http/reference.md)
documents every name on this page.

[Sans-IO](https://sans-io.readthedocs.io/) libraries parse
and produce the protocol bytes without touching a socket:

- [`h11`](https://h11.readthedocs.io/) for HTTP/1.1
- [`h2`](https://python-hyper.org/projects/h2/) for HTTP/2
- [`wsproto`](https://python-hyper.org/projects/wsproto/) for WebSockets

`without-http` moves bytes between those libraries and `asyncio` sockets.
On the server,
`without-asgi`'s codecs translate between typed events
and the ASGI dictionaries an app expects.

To compare the client with httpx, aiohttp, and niquests,
or the server with uvicorn, hypercorn, and granian,
see [Alternatives](alternatives.md).
It also says which missing features are gaps and which are deliberate.

## Server

```python
from without_async import sleep_forever
from without_asgi import make_asgi_app
from without_http import serving

app = make_asgi_app(lifespan, http=router.dispatch, websocket=sockets.dispatch)

async with serving(app, host="127.0.0.1", port=8000):
    await sleep_forever()  # run until cancelled
```

The server speaks plain ASGI, so it runs _any_ ASGI app:
a [`without-web`](../without-web/index.md) router, a `without-asgi` handler,
or a third-party app written with Starlette or FastAPI.
The same app also runs under uvicorn without changes.

`serving(app, ...)` is an async context manager.
On entry it runs the app's lifespan startup, binds the socket,
and yields a `Server`.
Pass `port=0` to let the operating system pick a free port.
You decide how long the block stays open.
`sleep_forever()` covers the common case,
and your own loop can handle signals or run several servers at once.

The `Server` holds the bound address and a live count of open connections:

```python
async with serving(app, port=0) as server:
    ...  # hit http://{server.host}:{server.port}; server.in_flight is the live count
```

When the block exits, the server stops accepting connections,
cancels the ones still open, and then runs the app's lifespan shutdown.
It doesn't wait for running requests to finish,
so a client with a request in flight sees its connection close.

### Lifespan

The server runs the app once with a `lifespan` scope,
sending `startup` on entry and `shutdown` on exit.
An app that doesn't support lifespan raises before it acknowledges startup.
The server then serves it without a lifespan cycle,
which is the standard ASGI fallback.
If the app reports that startup or shutdown failed,
`serving` raises `LifespanError`.

### Protocols

- **HTTP/1.1 keep-alive.**
  Sequential requests reuse one connection.
  Reuse depends on whether the request fully _arrived_,
  not on whether the app read it.
  FastAPI, for example, never calls `receive` on a `GET` without a body.
  That connection is still reused, because the server consumes
  the unread events from `h11`'s buffer after the response.
  If the peer is still sending when the response goes out,
  the server closes the connection in a way that protects the response.
  See [Security](security.md#early-responses-and-connection-close).
- **HTTP/2.**
  Over TLS, the client and server select HTTP/2
  through [ALPN](https://datatracker.ietf.org/doc/html/rfc7301).
  Over cleartext, the client uses _prior knowledge_:
  it sends the HTTP/2 connection preface without negotiating.
  The server checks the first bytes for that preface before `h11` sees them,
  because `h11` would parse its `PRI` as an HTTP/1 method.
  Each request stream runs its own invocation of the app,
  so many requests run at once over one connection.
  Response bodies respect each stream's flow-control window.
- **WebSockets.**
  A WebSocket connection starts from the HTTP/1.1 `Upgrade` header
  and carries messages in both directions at once.
  If the app sends `websocket.close` before `websocket.accept`,
  the server responds with an HTTP `403`, as the ASGI specification requires.
  WebSockets over HTTP/2 are not supported.

### TLS

Pass an `ssl.SSLContext` as `ssl_context` to serve `https` and `wss` directly.
`server_ssl_context` builds one for the common case
and offers HTTP/2 and HTTP/1.1 through ALPN.
`ssl_handshake_timeout` and `ssl_shutdown_timeout` bound the TLS handshake
and the TLS close.

Over TLS, every scope carries
the ASGI [`tls` extension](https://asgi.readthedocs.io/en/latest/specs/tls.html).
An app calls `parse_tls` to get the negotiated version
and the client's certificate chain in PEM form,
with the certificate's subject
as an [RFC 4514](https://datatracker.ietf.org/doc/html/rfc4514) distinguished name.
To require client certificates (mTLS),
configure verification on your own `ssl.SSLContext`.

Two fields of the extension are always `None`, which the specification permits.
`server_cert` is missing because an `ssl.SSLContext` never exposes
the certificate it loaded.
`cipher_suite` is missing because `SSLObject.cipher()` reports a suite by name,
without its IANA identifier.

### When a handler fails

If a handler raises before it starts a response, the server sends a `500`.
If the response has already started, the client sees it cut short.
Either way the failure stays with that request.
Over HTTP/1.1 the server then closes that one connection.
Over HTTP/2 only the failed stream ends, and the others continue.

### Connections and load

`asyncio.start_server` runs the accept loop.
It survives transient accept errors by pausing and retrying,
and it binds every address that `host` resolves to.

`max_pending_connections` sets the kernel's listen backlog:
the queue of connections that the operating system has accepted
and the server has not.
When the queue is full,
the operating system drops or refuses further connection attempts.

The server doesn't cap the number of open connections.
The backlog and the operating system's own limits provide that backpressure,
and `Server.in_flight` reports the count for metrics.

To limit how many _requests_ run at once,
wrap your HTTP handler in `without-asgi`'s `limit_concurrent_requests`.
It responds to the excess with a `503`.
Prefer it to a connection limit,
because one HTTP/2 connection can carry many requests.

### Resource bounds

On a public network, a peer can stall, flood,
or send more than you want to hold in memory.
`serving` takes a bound for each case.
Set them where you assemble the app,
for example from a settings value parsed from the environment.

| Bound | Default | What it limits |
|---|---|---|
| `idle_timeout` | off | How long a peer may go without sending data, mid-exchange or on an idle WebSocket. This stops a [slowloris](https://en.wikipedia.org/wiki/Slowloris_(cyber_attack)) attack. |
| `max_concurrent_streams` | 100 | Open HTTP/2 streams per connection, advertised to the client. |
| `max_stream_resets` | 200 | HTTP/2 stream resets one connection may issue before the server drops it. |
| `max_incomplete_event_bytes` | 16 KiB | Bytes of an unfinished HTTP/1.1 event: a request line and its headers, or a chunk header. Past it, the server responds with a `431`. |
| `max_header_list_bytes` | 64 KiB | The _uncompressed_ size of an HTTP/2 header list, advertised as `MAX_HEADER_LIST_SIZE`. This stops an HPACK bomb: a small compressed header block that expands to a huge one. |
| `max_websocket_message_bytes` | off | The size of a WebSocket message after its fragments are joined. |
| `close_timeout` | 5 seconds | How long a closing connection waits for the peer to take a response that is already queued. |

Some of these need more explanation:

- **The two HTTP/2 stream bounds work together.**
  They stop the Rapid Reset flood
  ([CVE-2023-44487](https://nvd.nist.gov/vuln/detail/CVE-2023-44487)),
  where a client opens and resets streams as fast as it can.
  A reset also cancels the task running the app for that stream.
- **The two header bounds measure different things,**
  so each has its own setting.
  Each default is the protocol library's own.
- **`close_timeout` protects the file descriptor.**
  `asyncio` releases a socket only once its write buffer drains.
  A peer that stops reading could otherwise hold the descriptor,
  and a shutdown, indefinitely.
  When the bound passes, the server aborts the connection
  and the peer loses whatever it hadn't received.

HTTP/2 request bodies need no setting.
The server acknowledges body data only as the app reads it,
so the flow-control window limits how much is buffered.

To cap the size of a request body under any server,
wrap your HTTP handler in `without-asgi`'s `limit_request_body`.
It responds with a `413`.

### Where the I/O happens

`h11_wire`, `h2_wire`, and `ws_wire` are pure functions
between each protocol library's events and `without-asgi`'s types.
Their unit tests open no sockets.
On the server side, only `server.py` performs I/O.

## Client

A client is a function from a request to a response:

```python
type Client = Callable[[ClientRequest], Awaitable[ClientResponse]]
```

That is the whole interface, and several things implement it:

- A `ConnectionPool` sends the request over the network.
- Middleware wraps one client to make another.
- The clients in [Testing](testing.md) respond in memory.

You use any of them through `request`.
It builds the `ClientRequest`, calls the client,
and closes the response body when the block ends:

```python
from without_http import ConnectionPool, request

async with ConnectionPool() as pool:
    async with request(pool, "GET", "http://127.0.0.1:8000/items") as (head, body):
        assert head.status == 200
        data = await body.read()
```

`request` treats every client the same way.
A test can therefore replace the network by passing a different client,
with no other change to the code under test.

### The response: a `(head, body)` split

`request` yields a `ClientResponse`.
It is a `NamedTuple`, so you can keep it whole or unpack it:

```python
async with request(client, "GET", url) as response:  # response.head, response.body
    ...
async with request(client, "GET", url) as (head, body):  # unpacked, types preserved
    ...
```

`head` is a `ResponseHead`: a value with the status and the headers.
`body` is a `ResponseBody`: a live stream that you consume separately.
The split lets you decide what to do from the status before you read the body.
A server handler sees a request the same way,
as a `scope` value and a stream of body events.

`ResponseHead` has the same fields as `without-asgi`'s `ResponseStart`,
and it is a separate type on purpose.
`ResponseHead` is filled by a parser, so it has no defaults,
and a field the parser forgot fails loudly.
`ResponseStart` is built by an app, so it has defaults for convenience.

### Buffered and streaming, both directions

Request and response bodies can each be buffered or streamed.

- **Request.**
  Pass `bytes` as `body=` to send a buffered body.
  Pass a `Stream[bytes]`, which is any async iterable of chunks, to stream it.
- **Response.**
  Iterate over `body` to process chunks as they arrive,
  or call `await body.read()` to get all of it.

```python
async def upload() -> AsyncIterator[bytes]:
    for path in paths:
        yield path.read_bytes()


async with request(pool, "POST", url, body=upload()) as (head, body):
    async for chunk in body:  # stream the response as it arrives
        sink.write(chunk)
```

When you have a _value_ to send rather than bytes, pass
a [`Content`](../without-asgi/index.md#content-a-body-and-what-it-is).
It carries the encoded body together with the `content-type` that describes it.
A server handler responds with the same type:

```python
from without_asgi import json_content

async with request(client, "POST", url, body=json_content(order)) as (head, body):
    ...
```

`without-asgi` has three functions that build one:

- `json_content` encodes JSON.
- `form_content` encodes a URL-encoded form,
  which is what OAuth2 token endpoints take.
- `multipart_content` encodes a file upload
  ([RFC 7578](https://datatracker.ietf.org/doc/html/rfc7578)).
  It returns a `StreamingContent`, so large files are streamed.
  If you need a body you can send twice, or a `content-length`,
  `await ...buffered()` turns it into a `Content`.

An explicit `headers=` wins over the headers in the content,
so you can override the `content-type` without rebuilding the body.

A connection is released when its response body is finished.
An HTTP/1.1 connection returns to the pool only if the body was read to the end.
After a partial read the pool closes it,
because unread bytes remain on the wire.
An HTTP/2 stream that you abandon early is reset.
`request` closes the body when its block exits,
so a body you never read still releases its connection.

### Trailers

A response can carry headers after its body.
gRPC's `grpc-status` is the common case.
By default the client drops these **trailers**:
`async for chunk in body` and `await body.read()` yield only `bytes`.
A server can therefore add a trailer
without breaking a client that doesn't ask for it.

When you know that an endpoint uses trailers, ask for them:

```python
data, trailers = await body.read_with_trailers()  # trailers: tuple[ResponseTrailers, ...]
# or, while streaming: async for item in body.events():  # bytes | ResponseTrailers
```

`read_with_trailers` returns every trailer block, or an empty tuple.
If you require a trailer, check for it yourself.

### Connection pooling

`ConnectionPool` groups connections by origin (scheme, host, and port).
How it uses them depends on the protocol:

- **HTTP/2** requests to one origin share a single connection.
- **HTTP/1.1** connections carry one request at a time.
  The pool lends an idle connection to a request
  and takes it back once the response body is read.

The origin and two settings decide the protocol:

- Over TLS, the pool offers HTTP/2 through ALPN
  and falls back to HTTP/1.1 if the server doesn't support it.
  `allow_http2=False` turns the offer off.
- Over cleartext, the pool uses HTTP/1.1.
  `force_http2_cleartext=True` makes it use HTTP/2 instead.
  Cleartext has no negotiation,
  so set it only when you know that the server supports HTTP/2.

To trust a private certificate authority, pass your own `ssl_context_factory`.

```python
async with ConnectionPool(allow_http2=True, ssl_context_factory=make_ctx) as pool:
    # eight concurrent requests, multiplexed over one h2 connection
    bodies = await asyncio.gather(*(fetch(pool, n) for n in range(8)))
```

Open the pool with `async with`, so that its connections are closed on exit.
A pool you construct without it still works for short-lived use,
but nothing closes the connections it keeps alive.

#### Limit connections per origin

Two settings limit HTTP/1.1 connections to one origin.
Both are unbounded by default, and both must be at least 1 when set.

- `max_connections_per_host` limits connections in use at once.
  At the limit, a request _waits_ for a connection to be returned.
  A `pool` [timeout](#timeouts) bounds that wait.
- `max_keepalive_per_host` limits _idle_ connections.
  At the limit, a returned connection is closed instead of kept.
  The pool can grow during a burst and shrink again afterward.
  A value above `max_connections_per_host` has no effect,
  because idle connections can't outnumber the ones that were in use.

The default leaves the limit to the operating system, as the server's does.

HTTP/2 needs no such setting.
The pool never opens more streams than the server allows
through `SETTINGS_MAX_CONCURRENT_STREAMS`, and further requests wait.

#### Replace connections that died in silence

A server that closes a connection says so,
and the pool checks for that before it reuses one.
A connection can also die without a word:

- A NAT or firewall drops the flow.
- A virtual machine is suspended and later resumed
  ([Fly.io](https://docs.fly.io/reference/suspend-resume)
  and [AWS Lambda MicroVMs](https://docs.aws.amazon.com/lambda/latest/dg/microvms-best-practices.html)
  both do this).
  The server closed its end in the meantime, and the machine never heard.

The socket still looks open, so a request sent on it waits for a reply that can't come.
The pool avoids such connections in two ways.
You can also have it ask an HTTP/2 server whether it is still there,
or tell it about a change yourself.

**`max_idle` limits how long a connection may be silent before the pool stops reusing it.**
It is 15 seconds by default.
A connection that has heard nothing from the server for longer
gets no more requests, and the next request opens a new one.
`None` turns the limit off.

The pool measures the silence on two clocks and uses the longer result,
because a suspend misleads each of them.
The monotonic clock stops while the machine is suspended.
The wall clock is wrong when the machine resumes,
and the platform corrects it
[some time later](https://community.fly.io/t/better-paradox-prevention-suspend-resume-clocks/25959).

A short limit costs a new connection after each quiet period.
A long one leaves a gap.
If a connection was in use less than `max_idle` before a suspend,
a request sent before the wall clock is corrected can still go out on it.
To close that gap, pass a `wall_clock` that is right as soon as the machine resumes,
such as a function that reads the host's clock:

```python
async with ConnectionPool(max_idle=timedelta(seconds=30), wall_clock=host_time) as pool:
    ...
```

`wall_clock` returns seconds, as `time.time` does.

**A silent timeout retires an HTTP/2 connection.**
Many requests share one HTTP/2 connection,
so a dead one would fail each of them in turn.
When a `read` or `write` [timeout](#timeouts) expires
and nothing at all arrived on the connection during that wait,
later requests get a new connection,
as do requests still waiting for the server's HTTP/2 stream limit.
If anything did arrive, only that one response is slow, and the connection stays.

**`http2_ping` asks a silent HTTP/2 server whether it is still there.**
It is off by default.
Turn it on if your servers can take a long time to send anything,
as a language model or a long poll can:

```python
from datetime import timedelta

from without_http import ConnectionPool, Http2Ping

async with ConnectionPool(http2_ping=Http2Ping(interval=timedelta(seconds=10))) as pool:
    ...
```

When nothing has arrived for `interval` on a connection with open requests,
the pool sends a
[`PING`](https://www.rfc-editor.org/rfc/rfc9113.html#section-6.7) frame,
which HTTP/2 requires the server to acknowledge.

- If the server acknowledges it, the connection stays in use, however slow the responses are.
  Without pings, a server that is silent for longer than `max_idle`
  gets a second connection for the next request.
- If nothing arrives within `timeout` (15 seconds by default),
  the pool closes the connection,
  and every request open on it raises `ConnectionError`.
  The server might have processed those requests, so retry only the idempotent ones.

`interval` must be shorter than `max_idle`,
because a later `PING` would come after the pool had given up on the connection.
Leave enough time between the two for the acknowledgement to arrive.

Idle connections get no pings, so they still depend on `max_idle`.
HTTP/1.1 has no equivalent, and there the setting does nothing.
Some servers close a connection that sends pings too often.
[gRPC servers](https://github.com/grpc/grpc/blob/c560bbe5a9dfd2fcc83d5666cebfd86b1dd9bdab/doc/keepalive.md)
expect at least five minutes between them by default while no data is flowing,
so for those, raise the server's limit or leave this off.

**`retire()` replaces every connection now.**
Call it when something tells you that the network changed,
such as the `/resume` hook of a Lambda MicroVM:

```python
async def resumed() -> None:
    pool.retire()
```

It closes idle connections at once and doesn't wait.
Requests already under way keep their connections until they finish.
Every later request goes to a new one,
as does a request still waiting for the server's HTTP/2 stream limit.

`max_idle` and `retire()` don't help a request
that was already waiting when its connection died.
Set a `read` timeout for that, or `http2_ping` over HTTP/2.
Without either, the request can wait for many minutes, or forever.

#### Change how the pool connects

`connect` is the only part of the pool that opens a network connection,
and you can replace it.
A proxy or Unix socket connector would go here.

The default is `tcp_connect()`.
It resolves the host with `getaddrinfo`
and then connects with
[aiohappyeyeballs](https://github.com/aio-libs/aiohappyeyeballs),
the implementation that aiohttp uses.
That library follows
[RFC 8305](https://datatracker.ietf.org/doc/html/rfc8305) (Happy Eyeballs):
if one address hasn't connected after 250 ms, it starts trying the next.
If a host has both IPv4 and IPv6 addresses and its IPv6 route is broken,
a connection costs that short delay rather than a full connect timeout.

`tcp_connect` takes two settings:

- `happy_eyeballs_delay` changes the delay.
  `None` tries the addresses strictly in turn.
- `resolve` replaces name resolution with your own function
  from a host and port to addresses.
  Use it for a DNS cache, for DNS over HTTPS,
  or to supply fixed addresses in a test.

No DNS cache ships, because `getaddrinfo` doesn't report how long a record is valid.
How stale an address may be is for you to decide.

### Duplex and bidirectional streaming

The client sends the request body in a background task
while it reads the response.
A server can therefore respond before the whole body has been sent.

This matters when a server rejects a large upload with a `413` or a redirect
and stops reading.
A client that sends everything first would block on its write
and never read the response.
This client reads it.

Because the request body is a stream, you can also feed it
_in reaction to_ the response, as a gRPC bidirectional call does:

```python
outbound: asyncio.Queue[bytes | None] = asyncio.Queue()


async def request_body() -> AsyncIterator[bytes]:
    while (chunk := await outbound.get()) is not None:
        yield chunk


await outbound.put(first_message)  # client speaks first
async with request(pool, "POST", url, body=request_body()) as (head, body):
    async for message in body:
        await outbound.put(reply_to(message))  # or None to end the request
```

You own the order of messages,
and an order that leaves both sides waiting deadlocks.
The client doesn't prevent that by buffering the body or finishing it first,
because either would make this pattern impossible.
Set a `read` or `write` [timeout](#timeouts)
to turn such a deadlock into an error.

How well this works depends on the protocol:

- **Over HTTP/2** it works fully,
  because each direction has its own flow control.
  The client sends the request head before the first body chunk is ready,
  so either side can speak first.
- **Over HTTP/1.1** the same code runs,
  but many servers and proxies don't support full duplex.
  Rely on it there for early responses, not for conversations.

Early responses also affect how each side may safely close a connection.
See [Security](security.md#early-responses-and-connection-close).

### Server-Sent Events

`without-asgi` parses and produces the
[Server-Sent Events](../without-asgi/sse.md) format,
since that needs no network.
To read a single stream, parse the response body:

```python
from without_asgi import parse_events

async with request(client, "GET", url) as (head, body):
    async for event in parse_events(body):
        ...
```

Event streams drop, and a client is expected to reconnect.
`subscribe` does that.
When a stream ends it waits,
then opens another connection that carries `Last-Event-ID`,
so the producer can resume where the consumer stopped.
You see one continuous stream of events:

```python
from without_http import subscribe

events = subscribe(lambda headers: pool(ClientRequest("GET", url, headers)))
async for event in events:
    if done(event):
        break
await events.aclose()  # releases the connection there and then
```

The resumption point moves on an event with an `id:`,
and also on a `Checkpoint`.
A `Checkpoint` is a frame with only an id,
which a producer sends after skipping events you didn't ask for.
If `subscribe` ignored it, a reconnect would replay from before the skip.

#### Why `subscribe` takes a function

You pass `subscribe` a _function_ that opens one connection,
not a `ClientRequest`.
A request body is a stream that can be read only once.
If `subscribe` sent the same request again,
every attempt after the first would have an empty body.
Building the request inside the function avoids that.
It also lets an event stream use `POST`,
as MCP's Streamable HTTP transport does.

`subscribe` passes the function the headers it needs:
`accept: text/event-stream`, and `last-event-id` once there is one.
Use `merge` to combine them with your own
and to choose which side wins when both set a header.

#### What it retries

- **Not an event stream.**
  A status other than `200`, or a content type other than `text/event-stream`,
  raises `NotAnEventStream` and ends the subscription.
- **The first connection.**
  Its errors propagate, so you learn at once that an endpoint is unreachable.
- **An established stream.**
  The end of the stream, an `OSError`, or a timeout leads to a reconnect,
  whether it happens on the stream or on a later attempt.
  This is routine: a proxy might close every stream after 60 seconds.
  A server that closes the connection partway through a response counts too,
  because the client raises `ConnectionError` for it, which is an `OSError`.

This is the only retry loop in `without-http`.
A general `retry()` would have to invent a policy,
which is why [none ships](alternatives.md#what-stays-absent).
Here the protocol supplies the policy:
`retry:` gives the wait, `id:` gives the resumption point,
and the specification says when to stop.

#### How long it waits

`subscribe` waits for `reconnect` (3 seconds)
until the producer sends a `retry:` value, and then uses that value.
It keeps the value between `minimum_reconnect` (100 ms)
and `maximum_reconnect` (5 minutes),
because a producer's value can be hostile or wrong.
A zero would make the client reconnect in a tight loop.
A huge value would leave the subscription silent, with no error to notice.
Widen the range for a producer you trust, or narrow it for one you don't.

If the minimum is greater than the maximum,
`subscribe` raises a `ValueError` when you call it,
before it sends any request.
`sleep` is an argument too,
so a test can run without waiting and you can add jitter.

### Timeouts

By default a request has no timeouts.
If a connection hangs or a server stalls, the request waits until you cancel it.
How long is too long depends on your caller's time budget,
which the client can't know, so you set each timeout yourself:

```python
from datetime import timedelta

from without_http import Timeout, deadline, request

async with request(pool, "GET", url, timeout=Timeout(read=timedelta(seconds=5))) as (head, body):
    ...

# or as a default for everything sent through one client
budgeted = deadline(Timeout(connect=timedelta(seconds=10), read=timedelta(seconds=30)))(pool)
```

The timeout is part of the `ClientRequest`, not of the pool.
Callers with different budgets can share one pool,
and middleware can change the timeout like any other field.
A retry might shorten it for each attempt, for example.
`deadline` applies a default to requests that set no timeout,
and leaves the others alone.

Each field is a `timedelta`, or `None` to turn it off.
There is no single value that sets all four,
because one duration means little across four different phases.

Each timeout bounds _inactivity_, not the total.
It starts again whenever there is progress,
so a slow transfer that keeps moving is never stopped.
To cap the total time,
put the whole request inside `async with asyncio.timeout(t)`.

#### What each timeout bounds

| Field | Phase | On the network |
|---|---|---|
| `connect` | Opening a connection | DNS resolution, the TCP connect, and over TLS the handshake with its ALPN negotiation |
| `write` | Sending the next chunk of the request body | A socket write; over HTTP/2, also waiting for the flow-control window to open |
| `read` | Waiting for the next piece of the response: its head, a body chunk, or trailers | A socket read; over HTTP/2, the next frame for this stream |
| `pool` | Waiting for a free connection | Nothing: the request is waiting for the per-host limit, or for a free HTTP/2 stream |

Over HTTP/2, `read` and `write` measure progress on _your_ stream.
A `read` timeout can fire while the connection is busy with other streams.

!!! warning "A long upload can trip `read`"
    The client starts waiting for the response
    as soon as it has sent the request head, while the body is still being sent.
    If the server sends nothing until the upload ends,
    set `read` longer than the upload takes.

#### What to do when one fires

Each timeout raises its own error.
All of them derive from `HTTPTimeout`, which is a `TimeoutError`,
so `except TimeoutError` catches any of them.
The specific type says how far the request got,
which decides whether a retry is safe:

| Error | How far the request got | Safe to retry? |
|---|---|---|
| `PoolTimeout` | It was never sent. | Always. The fix is often to send less at once. |
| `ConnectTimeout` | No connection was established. | Always, even if the request isn't idempotent. You can also try another origin. |
| `WriteTimeout` | It was partly sent. | Only if it is idempotent. The client discards the connection. Over HTTP/2 it discards the stream, and [the connection too](#replace-connections-that-died-in-silence) if the server was silent throughout. |
| `ReadTimeout` | The head was sent, and possibly the whole body. | Only if it is idempotent, because the server may have processed it. If the response had started, decide whether to keep the part you have. |

### TCP keepalive

A pooled connection can sit idle for a long time between requests,
and its peer can go away while it waits.
There are two cases:

- **The server closes the connection.**
  It sends a TCP `FIN`, which `asyncio` reports.
  The pool checks for that before it reuses a connection,
  and opens a new one if needed.
- **The server vanishes.**
  It crashes, the network splits, or a firewall drops the flow.
  No `FIN` arrives, so the connection looks usable
  until a request stalls on it.
  With no timeouts set, that request waits forever.

TCP keepalive handles the second case while the connection is idle.
The kernel probes it
and closes it when the peer stops responding.
[`max_idle`](#replace-connections-that-died-in-silence) covers the time
before the probes have run.
Linux doesn't probe while sent data is waiting to be acknowledged,
so keepalive can't end a request that has already stalled.
Use a [timeout](#timeouts) for that,
or [`http2_ping`](#replace-connections-that-died-in-silence) over HTTP/2.

The pool turns keepalive on by default, through `socket_options`:

```python
from without_async import Seconds
from without_http import ConnectionPool, tcp_keepalive

# The default: probe after 60s idle, every 10s, drop after 6 unanswered probes.
async with ConnectionPool() as pool:
    ...

# Tune the probe timing, or pass () to leave the kernel's own defaults alone.
async with ConnectionPool(socket_options=tcp_keepalive(idle=Seconds(30), interval=Seconds(5), count=4)) as pool:
    ...
```

`idle` and `interval` are counts of
[`Seconds`](../without-async/index.md#durations-that-cross-an-integer-boundary-without_asyncdurations),
because the kernel accepts only whole seconds.
A finer duration would have to be truncated, so the type rules it out.
`count` is a number of probes.

`SO_KEEPALIVE` works on every platform.
The timing settings use the platform's own options,
which on Linux are `TCP_KEEPIDLE`, `TCP_KEEPINTVL`, and `TCP_KEEPCNT`.
Where a platform lacks one, that setting stays at the system default.

### Socket options

`tcp_keepalive` returns a tuple of `(level, option, value)` triples,
and so do `send_buffer_size` and `receive_buffer_size`.
Add the tuples together to combine them:

```python
from without_http import ConnectionPool, receive_buffer_size, send_buffer_size, serving, tcp_keepalive

async with ConnectionPool(socket_options=tcp_keepalive() + send_buffer_size(1 << 16)) as pool:
    ...

# On the server, options apply to the *listening* socket.
async with serving(app, socket_options=receive_buffer_size(1 << 16)) as server:
    ...
```

Options are applied in order, and `()` applies none.
Passing `socket_options` to a pool _replaces_ its default,
so include `tcp_keepalive()` if you want to keep it.

`send_buffer_size` and `receive_buffer_size` set `SO_SNDBUF` and `SO_RCVBUF`.
Use them when you need a buffer of a known size.
Otherwise Linux tunes each buffer automatically,
up to the maximum in `net.ipv4.tcp_wmem` or `tcp_rmem`.
[The kernel's documentation](https://docs.kernel.org/networking/ip-sysctl.html)
says that setting the option turns this off:
"Calling `setsockopt()` with `SO_SNDBUF` disables automatic tuning of
that socket's send buffer size".

The value is a bound rather than an exact size.
Per [`socket(7)`](https://man7.org/linux/man-pages/man7/socket.7.html),
Linux caps it at `net.core.wmem_max` or `rmem_max`,
then stores and reports double what you set, to leave room for bookkeeping.

A connection inherits its buffer sizes from the listening socket.
`receive_buffer_size` on `serving` therefore bounds
how much the kernel buffers from a peer whose body the server hasn't read.
Options that apply only to a single connection have no effect there.
`TCP_NODELAY` is the notable one,
and `asyncio` already sets it on every TCP connection.

### Client middleware

A `ClientMiddleware` is a function from a `Client` to a `Client`.
Combine several with `stack`, apply the result to a pool,
and pass the client you get to `request`:

```python
from without_http import ConnectionPool, CookieJar, bearer_auth, cookies, follow_redirects, request, stack

jar = CookieJar()
async with ConnectionPool() as pool:
    client = stack(bearer_auth("..."), follow_redirects(), cookies(jar))(pool)
    async with request(client, "GET", url) as (head, body):
        ...
```

`stack` is the same function that combines server middleware.
A server middleware also receives a state and a scope.
A client middleware needs neither, because the request is the value it changes.

The pool has no middleware of its own.
The order is visible where you write it,
and several clients can share one pool,
such as one that sends credentials and one that doesn't.

Middleware can change the whole request on the way out:
its headers, URL, body, or timeout.
It can also wrap the response on the way back.

#### Write your own

If your middleware changes the request and the response independently,
build it with `wrap`:

```python
from without_http import ClientResponse, wrap

byte_counter = wrap(response=lambda r: ClientResponse(r.head, counting(r.body)))
```

If the two sides share state, as in `cookies`,
or the middleware sends more than one request, as in `follow_redirects`,
write it as a function that takes a `Client` and returns one.

#### Add headers

Two middlewares add headers, and the header decides which one you need:

- `add_headers` adds its headers to every request,
  even if the request already has them.
  Use it for a header that may repeat,
  such as `accept`, `via`, or a trace header.
- `default_headers` adds each header only if the request doesn't have it.
  Use it for a header
  that [RFC 9110](https://datatracker.ietf.org/doc/html/rfc9110) allows only once,
  such as `authorization` or `user-agent`, and for an API key.
  With `add_headers`, such a request would carry two copies
  and the server would have to pick one.

Three more middlewares are built on `default_headers`.
A request that sets the header itself keeps its own value:

- `basic_auth(username, password)` sends
  [RFC 7617](https://datatracker.ietf.org/doc/html/rfc7617) `Basic` credentials.
- `bearer_auth(token)` sends `authorization: Bearer <token>`.
  APIs disagree on the prefix, so you can change it with `scheme="Token"`,
  or send the bare token with `scheme=""`.
- `user_agent(...)` sends a `user-agent`.
  The client sends none by default, and some APIs (GitHub's) refuse that.
  With no arguments it sends `USER_AGENT`,
  which is `without-http/<version>` for the installed version.
  Arguments are joined with spaces:
  `user_agent("myapp/1.0", USER_AGENT)` sends both names,
  and `user_agent("myapp/1.0")` sends only yours.

These are defaults, so a caller can override them for one request.
If a header must not be overridden,
keep the composed client private instead of handing it out.

Digest authentication isn't implemented.
It responds to a challenge from the server,
so it would send more than one request, as `follow_redirects` does.

#### Decompress responses

`decompress()` offers `accept-encoding: br, gzip, zstd`
and decodes the response body as it streams.
A request that sets its own `accept-encoding` keeps it.

The middleware removes the `content-encoding` and `content-length` headers,
which described the encoded bytes.
A response in an encoding it doesn't know passes through unchanged.
If a compressed body ends early,
reading it raises `ConnectionError` instead of returning part of the data.

A gzip or zstd body can be several compressed streams in a row.
Joining two `.gz` files makes one, and so does `bgzip`.
`decompress` decodes all of them, not only the first.

Decompression is middleware so that the pool never changes bytes on its own.
Call the undecorated client to get the encoded body.

#### Compress requests

`gzip_compress()`, `zstd_compress()`, and `brotli_compress()`
compress request bodies as they stream.
A client can't ask which encodings a server accepts before it sends,
so use these only with a server that you know decodes the encoding.
You can compress everything one client sends,
or a single request with `request(gzip_compress()(client), ...)`.

Each function takes the codec's own arguments.
It builds one compressor immediately,
so a bad argument fails when you create the middleware,
not on the first request.
Two arguments differ from what you might expect:

- `brotli_compress` defaults to quality 11, the maximum.
  The server's default is lower.
  A client often compresses a body it already holds,
  where the better ratio is worth the time.
  A server compresses every response.
- `zstd_compress` accepts a `zstd_dict`.
  The `zstd` encoding has no way to name the dictionary,
  so the server must already have the same one.

The server's counterpart is `without-asgi`'s
[`compress()`](../without-asgi/index.md#negotiated-response-compression).
It reads the `accept-encoding` that `decompress()` sends.
`without-asgi` also defines the compressors,
and its guide explains
[their arguments](../without-asgi/index.md#how-far-back-a-stream-can-reach).

#### Add an encoding

gzip and zstd come from the standard library.
Brotli comes from [Google's bindings](https://github.com/google/brotli),
which `without-http` installs because no real alternative exists
(see [the philosophy on dependencies](../philosophy.md#a-dependency-is-a-choice-so-take-only-the-ones-that-arent)).

You can add others in either direction:

- `decompress` takes a mapping from an encoding's name
  to a function that makes a `Decompressor`.
  It defaults to `DEFAULT_DECOMPRESSORS`.
  The `accept-encoding` offer comes from the mapping's keys,
  so the client never offers an encoding it can't decode.
- `compressing(coding, make_compressor)` makes a request middleware
  from a function that makes a `Compressor`.
  The three built-in ones use it.

To stream a request body, a codec must do more than compress.
Given one chunk at a time, zlib and zstd return almost nothing
until the stream ends, so the codec would hold the whole body in memory.
A `StreamingCompressor` can also end a block,
which releases each chunk as it is written.

`gzip_compressor`, `zstd_compressor`, and `brotli_compressor` make one.
Use them rather than `zlib.compressobj` or `zstd.ZstdCompressor`,
which are plain `Compressor`s.
A plain `Compressor` still produces a correct body,
but it holds the data until the end.
A body that arrives in one piece encodes to the same bytes either way.

#### Keep state in a value you own

When middleware needs state, you create the state and pass it in.
A `CookieJar` is the main example.
You pass the jar to `cookies(jar)`,
so which requests share cookies doesn't depend on
which requests share connections.
Two requests share cookies exactly when they share a jar.
See [Cookies](cookies.md) for how a jar matches cookies,
which ones it refuses, and when they expire.

### In-memory clients

`without_http.testing` has three more clients:

- `mock_client` responds from a function you write.
- `asgi_client` calls an ASGI app directly, with no wire protocol.
- `loopback_client` runs the real wire protocols without a socket.

Each is an ordinary `Client`,
so the code under test is the same code that uses the network.
For a test that writes raw bytes instead of requests,
`pipe()` and `served_pipe(app)` provide the two ends of a connection.
See [Testing](testing.md) for how much each one covers
and what none of them can reproduce.
