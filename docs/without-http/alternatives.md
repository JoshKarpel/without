# Alternatives

This page compares `without-http` with the libraries people usually reach for.
The client is compared with [httpx](https://www.python-httpx.org/),
[aiohttp](https://docs.aiohttp.org/),
and [niquests](https://github.com/jawah/niquests).
The server is compared with [uvicorn](https://github.com/encode/uvicorn),
[hypercorn](https://hypercorn.readthedocs.io/),
and [granian](https://github.com/emmett-framework/granian).

The tables are maintained by hand from each project's documentation,
issue tracker, changelog, or source, and cells link to where a claim came from.
In every table:

- `yes` and `no` record what those sources say.
- `?` means that none of them settled the question.
- "Third party" names a well-known add-on.

In the `without-http` column:

- `unwritten` marks a gap that needs no new interface.
  For the client, [How a gap closes](#how-a-gap-closes-here)
  describes what would fill it.
- `no` marks something that needs a new mechanism,
  or that is [left out on purpose](#what-stays-absent).
- `declined` marks something the project decided against,
  with the reasons on the linked issue.
- An issue number such as #11 refers to this project's own tracker.

httpx, aiohttp, and niquests are client _objects_.
The pool, the policies, and the API come together,
and you set redirects, cookies, authentication, and timeouts on that object.
In `without-http`, a client is one function type,
`ClientRequest -> Awaitable[ClientResponse]`.
The pool is one implementation of it,
and each policy is a middleware that wraps a client.
Many gaps below are therefore middleware that nobody has written yet.
Others, such as a WebSocket client and HTTP/3, are mechanisms that don't exist here.

## The client

### Protocols

| | without-http | httpx | aiohttp | niquests |
|---|---|---|---|---|
| HTTP/1.1 | yes | yes | yes | yes |
| HTTP/2 | yes, [on by default (ALPN)](index.md#connection-pooling) | [opt-in](https://www.python-httpx.org/http2/) (`http2=True`, optional extra) | no | [yes](https://github.com/jawah/niquests) |
| HTTP/2 cleartext, prior knowledge | yes ([`force_http2_cleartext`](index.md#connection-pooling)) | yes ([`http1=False, http2=True`](https://www.encode.io/httpcore/http2/)) | no | [yes](https://github.com/jawah/niquests) |
| HTTP/3 (QUIC) | no; [new mechanism](#how-a-gap-closes-here), [#11](https://github.com/JoshKarpel/without/issues/11) | no | no | [yes](https://github.com/jawah/niquests) |
| WebSocket client | no; [new mechanism](#how-a-gap-closes-here), [#69](https://github.com/JoshKarpel/without/issues/69) | no | [yes](https://docs.aiohttp.org/en/stable/client_quickstart.html#websockets) | [yes](https://github.com/jawah/niquests), including over HTTP/2 and HTTP/3 |
| WebSockets over HTTP/2 (RFC 8441 extended CONNECT) | no, client or server; [#21](https://github.com/JoshKarpel/without/issues/21) | no WebSocket client | no HTTP/2 | [yes](https://github.com/jawah/niquests) |
| Server-sent events | yes; the format is [a pure stream transform](../without-asgi/sse.md) in `without-asgi`, and [`subscribe`](index.md#server-sent-events) here reconnects and resumes | third party ([`httpx-sse`](https://github.com/florimondmanca/httpx-sse)) | third party ([`aiohttp-sse-client`](https://github.com/rtfol/aiohttp-sse-client)) | [yes](https://github.com/jawah/niquests) |

### Connections

| | without-http | httpx | aiohttp | niquests |
|---|---|---|---|---|
| Pooling with keep-alive | yes, [keyed by origin](index.md#connection-pooling) | yes | yes | yes |
| Default pool bounds | [unbounded per host](index.md#connection-pooling), [by position](#what-stays-absent) | [100 total, 20 keep-alive](https://www.python-httpx.org/advanced/resource-limits/) | [100 total, no per-host limit](https://docs.aiohttp.org/en/stable/client_reference.html#tcpconnector) | [10 hosts, 10 per host](https://niquests.readthedocs.io/en/latest/api.html) (requests defaults) |
| TCP keepalive probing | [on by default](index.md#tcp-keepalive); [HTTP/2 pings](index.md#replace-connections-that-died-in-silence) are opt-in | off; `socket_options` on the transport | ? | [protocol pings for h2/h3](https://niquests.readthedocs.io/en/latest/api.html) |
| Idle connection expiry | [15 s by default](index.md#replace-connections-that-died-in-silence), by the monotonic and wall clocks, so a suspended machine's connections expire | [5 s by default](https://www.python-httpx.org/advanced/resource-limits/), [monotonic clock](https://github.com/encode/httpcore/blob/10a658221deb38a4c5b16db55ab554b0bf731707/httpcore/_async/http11.py#L274-L276) | [15 s by default](https://docs.aiohttp.org/en/stable/client_reference.html#tcpconnector), [monotonic clock](https://github.com/aio-libs/aiohttp/blob/8d67a9e4d5ab98ebb55a20f231537bf35a8fd6e4/aiohttp/connector.py#L751-L757) | ? |
| Happy Eyeballs (dual-stack connect) | [on by default](index.md#connection-pooling) (250 ms, via aiohappyeyeballs; `tcp_connect()` tunes it) | no | [yes](https://docs.aiohttp.org/en/stable/client_reference.html#tcpconnector) | [yes](https://github.com/jawah/niquests) |
| DNS caching or custom resolution | resolution injectable ([`tcp_connect(resolve=)`](index.md#connection-pooling)); a cache is unwritten, [a `Resolve` wrapper](#how-a-gap-closes-here), [#75](https://github.com/JoshKarpel/without/issues/75) | ? | [cache with TTL](https://docs.aiohttp.org/en/stable/client_reference.html#tcpconnector) | [DoH, DoT, DoQ, DNSSEC, custom resolvers](https://github.com/jawah/niquests) |
| Unix domain sockets | unwritten; [a `Connect`](#how-a-gap-closes-here), [#72](https://github.com/JoshKarpel/without/issues/72) | yes ([`uds=`](https://www.python-httpx.org/advanced/transports/)) | yes ([`UnixConnector`](https://docs.aiohttp.org/en/stable/client_reference.html#unixconnector)) | ? |
| Proxies | unwritten; [a `Connect`](#how-a-gap-closes-here) for the `CONNECT` tunnel, [#73](https://github.com/JoshKarpel/without/issues/73) | [HTTP(S); SOCKS via extra](https://www.python-httpx.org/advanced/proxies/) | [HTTP](https://docs.aiohttp.org/en/stable/client_advanced.html#proxy-support); SOCKS [third party](https://github.com/romis2012/aiohttp-socks) | [HTTP(S) and SOCKS](https://github.com/jawah/niquests) |

### Requests and responses

| | without-http | httpx | aiohttp | niquests |
|---|---|---|---|---|
| Streaming bodies, both directions | [yes](index.md#buffered-and-streaming-both-directions) | [yes](https://www.python-httpx.org/quickstart/) | [yes](https://docs.aiohttp.org/en/stable/client_quickstart.html) | yes |
| Concurrent duplex (early responses, bidi) | yes, [full bidi](index.md#duplex-and-bidirectional-streaming) | [no](https://github.com/encode/httpx/issues/877), request sent fully first | no; WebSockets are the duplex path | [early responses](https://github.com/jawah/niquests) |
| Response trailers | [yes](index.md#trailers) | no | [no public API](https://github.com/aio-libs/aiohttp/issues/8452) | [yes](https://github.com/jawah/niquests) |
| Response decompression | yes, opt-in ([`decompress()` middleware](index.md#client-middleware): gzip, zstd, brotli; injectable coding table) | [yes](https://www.python-httpx.org/) (gzip; brotli/zstd extras) | yes ([`auto_decompress`](https://docs.aiohttp.org/en/stable/client_reference.html)) | yes |
| Request compression | yes, opt-in ([`gzip_compress()`/`zstd_compress()`/`brotli_compress()` middleware](index.md#client-middleware), per client or per call) | ? | yes ([`compress=`](https://docs.aiohttp.org/en/stable/client_reference.html), deflate, off by default) | ? |
| Multipart and form encoding | yes ([`form_content`, `multipart_content`](../without-asgi/index.md#content-a-body-and-what-it-is); multipart streams file parts) | [yes](https://www.python-httpx.org/quickstart/) | [yes](https://docs.aiohttp.org/en/stable/client_quickstart.html) | yes |
| Headers sent unbidden | [none](#what-stays-absent) (only `host` and body framing) | user-agent, accept, accept-encoding | user-agent and friends | requests-compatible set |

### Policy

| | without-http | httpx | aiohttp | niquests |
|---|---|---|---|---|
| Timeouts | [opt-in, per phase](index.md#timeouts), inactivity-based, typed errors | [5 s default](https://www.python-httpx.org/advanced/timeouts/) across four phases | [5 min total default](https://docs.aiohttp.org/en/stable/client_reference.html#clienttimeout) | [on by default, per method](https://niquests.readthedocs.io/en/latest/user/advanced.html) (30 s reads, 120 s writes) |
| Redirects | opt-in middleware ([`follow_redirects()`](index.md#client-middleware)) | built-in, [off by default](https://www.python-httpx.org/compatibility/) | built-in, on by default | built-in, on by default |
| Cookies | [explicit jar](cookies.md), attached by middleware | jar on the client | jar on the session | jar on the session |
| Auth helpers | Basic and bearer ([`basic_auth`, `bearer_auth`](index.md#client-middleware)); Digest unwritten, [a middleware](#how-a-gap-closes-here), [#74](https://github.com/JoshKarpel/without/issues/74) | [Basic and Digest](https://www.python-httpx.org/quickstart/) | [Basic](https://docs.aiohttp.org/en/stable/client_reference.html#basicauth) | Basic and Digest |
| Retries | [no, by position](#what-stays-absent) (mechanism ships, policy stays with the caller; the one loop that ships is [SSE reconnection](index.md#server-sent-events), whose policy is on the wire) | [connect phase only](https://www.python-httpx.org/advanced/transports/) (`HTTPTransport(retries=)`) | third party ([`aiohttp-retry`](https://github.com/inyutin/aiohttp_retry)) | off by default; [first-class `retries=`](https://niquests.readthedocs.io/en/latest/user/advanced.html) (urllib3 `Retry`) |
| Extension mechanism | [function composition over `Client`](index.md#client-middleware) | [event hooks](https://www.python-httpx.org/advanced/event-hooks/), custom transports | [client middlewares](https://docs.aiohttp.org/en/stable/client_reference.html) | requests-style hooks |
| Certificate revocation, OS truststore | no (inject `ssl_context_factory`) | ? | ? | [OCSP, CRL, OS truststore](https://github.com/jawah/niquests) |
| Synchronous API | [no, by position](#what-stays-absent) | yes | no | [yes](https://github.com/jawah/niquests) |

### Testing

| | without-http | httpx | aiohttp | niquests |
|---|---|---|---|---|
| Canned responses | [`mock_client`](testing.md) | [`MockTransport`](https://www.python-httpx.org/advanced/transports/) | third party ([`aioresponses`](https://github.com/pnuckowski/aioresponses)) | ? |
| Drive an app in memory | [`asgi_client`](testing.md) | [`ASGITransport`, `WSGITransport`](https://www.python-httpx.org/advanced/transports/) | [test server on a real socket](https://docs.aiohttp.org/en/stable/testing.html) | ? |
| Real wire protocols, no socket | [`loopback_client`, `pipe`](testing.md) | ? | ? | ? |

`loopback_client` and `pipe` run the real protocol code in memory,
so a test exercises HTTP framing without opening a port.
None of the other three documents an equivalent.
See [Testing](testing.md) for what each in-memory client covers and what none can.

### How a gap closes here

Each client gap marked `unwritten` fits an interface that already ships:

- **Digest authentication ([#74](https://github.com/JoshKarpel/without/issues/74))**
  would be a middleware.
  Digest responds to a challenge from the server,
  so the middleware would send a second request, as `follow_redirects` does.
- **Unix sockets ([#72](https://github.com/JoshKarpel/without/issues/72))
  and choosing a local address** would each be a `Connect`,
  the function that a pool uses to open a connection.
  `tcp_connect` is the one that ships.
- **Proxies ([#73](https://github.com/JoshKarpel/without/issues/73))**
  that use a `CONNECT` tunnel would also be a `Connect`.
  A cleartext forward proxy wouldn't fit.
  It needs the absolute URL in the request line,
  and the pool writes that line itself.
- **DNS caching ([#75](https://github.com/JoshKarpel/without/issues/75))**
  would be a `Resolve` function that holds the cache,
  passed as `tcp_connect(resolve=...)`.
  None ships because `getaddrinfo` doesn't report how long a record is valid,
  so how stale an address may be is the caller's choice.

Two gaps need new mechanisms, and they are the expensive ones:

- **A WebSocket client ([#69](https://github.com/JoshKarpel/without/issues/69))**
  needs a new API over `wsproto`.
  Only the server's half of the wire mapping (`ws_wire`) exists.
  WebSockets over HTTP/2 ([#21](https://github.com/JoshKarpel/without/issues/21))
  are a separate addition.
  `wsproto`'s high-level connection is tied to the HTTP/1.1 handshake,
  so the client and the server would both use its `frame_protocol` directly.
- **HTTP/3 ([#11](https://github.com/JoshKarpel/without/issues/11))**
  needs a new wire module over a QUIC library,
  in the same sans-IO style as `h11_wire` and `h2_wire`.
  It is the largest item on this page.
  Its constraints are settled:
  `aioquic` as an optional extra, TLS only,
  and turned on through `serving` beside the TCP listener.
  The server would send `Alt-Svc` only when it serves HTTP/3 itself.

### What stays absent

These are deliberate, and each has a cost:

- **No synchronous API.**
  A second, synchronous client type would need its own version of every middleware.
  The cost falls on scripts and the REPL, which need an `asyncio.run` wrapper.
  httpx and niquests serve them directly.
- **No default timeouts.**
  How long to wait depends on the caller's [time budget](index.md#timeouts),
  which the client doesn't know.
  The cost is that a request to a stalled server waits until you cancel it.
  httpx's 5-second default is friendlier when you start out.
- **No headers sent unbidden.**
  A request carries what you gave it, plus only `host` and body framing.
  The cost is that some servers behave differently without a user-agent,
  and a few (the GitHub API) refuse the request.
  Add `user_agent()` to send one,
  and `decompress()` to offer `accept-encoding`.
- **No retry middleware.**
  See [Why there is no retry middleware](#why-there-is-no-retry-middleware).
- **Unbounded connections per host by default.**
  The operating system sets the limit, as it does for the server
  ([Connection pooling](index.md#connection-pooling)).
  The cost is that a runaway caller opens sockets until the system refuses.
  httpx would queue at 100.

#### Why there is no retry middleware

A `retry()` middleware would have to choose how many attempts to make,
how long to wait, which statuses to retry, and what to do with `Retry-After`.
The caller knows more about each of those,
and so does a system above it such as `without-durability`, which re-runs steps.
A shipped version would gain another option for each new user.

What you need to write a safe loop does ship:

- Each phase raises its own error.
  You can retry a `ConnectTimeout` and not a `ReadTimeout`.
- The `Timeout` is part of the request, so each attempt can shorten it.
- A `Content` body is a value that you can send again.
- The pool checks that an idle connection is still open before it reuses it,
  and [stops trusting one that has been silent for too long](index.md#replace-connections-that-died-in-silence).
  That prevents the most common stale-connection failures.

The first cost is that you write the loop yourself.
Remember to close the failed response, so that its connection is released.
The second is a race.
A server can close an idle connection just after the pool checks it,
and that error reaches you.
Some clients hide it by replaying idempotent requests.
If it turns out to matter in practice, the fix belongs in the pool.

[`subscribe`](index.md#server-sent-events) is the one retry loop that ships.
An event stream supplies its own policy:
`retry:` gives the wait, `id:` gives the resumption point,
and the specification says which responses end it.
Its settings give a first wait and limit how far the server's value is trusted.

## The server

A `without` app is a plain ASGI app, so you can run it under any of these servers.
If raw HTTP/1.1 throughput matters most, use uvicorn or granian.
`without-http` is written in Python and doesn't compete on speed.
Choose it for:

- HTTP/2, including over cleartext, which uvicorn doesn't support.
- Typed [resource bounds](index.md#resource-bounds) for each connection.
- `served_pipe`, which runs the same server in memory,
  so a protocol test needs no port.

aiohttp's server isn't in these tables.
It is a framework with its own application type,
so an app written for it doesn't run on an ASGI server.

### Protocols and applications

| | without-http | uvicorn | hypercorn | granian |
|---|---|---|---|---|
| HTTP/1.1 | yes | yes ([`httptools` or `h11`](https://github.com/encode/uvicorn)) | yes | yes |
| HTTP/2 | [yes](index.md#server) | [no](https://github.com/encode/uvicorn) | [yes](https://hypercorn.readthedocs.io/en/latest/discussion/http2.html) | [yes](https://github.com/emmett-framework/granian) |
| HTTP/2 cleartext, prior knowledge | yes ([preface sniffed](index.md#server)) | no | [upgrade only](https://hypercorn.readthedocs.io/en/latest/discussion/http2.html) (no upgrade or ALPN reads as HTTP/1.1) | undocumented (`--http 2` reportedly serves it) |
| HTTP/3 (QUIC) | no; [#11](https://github.com/JoshKarpel/without/issues/11) | no | [optional](https://pypi.org/project/hypercorn/) (`hypercorn[h3]`, aioquic) | [no](https://github.com/emmett-framework/granian) |
| WebSockets | [over HTTP/1.1](index.md#server) only; HTTP/2 is [#21](https://github.com/JoshKarpel/without/issues/21) | yes ([`websockets` or `wsproto`](https://uvicorn.dev/settings/)) | [over HTTP/1 and HTTP/2](https://pypi.org/project/hypercorn/) | [yes](https://github.com/emmett-framework/granian) |
| ASGI lifespan | yes, with the no-lifespan fallback | [yes](https://uvicorn.dev/settings/) | yes | yes |
| WSGI apps | [no, by position](#what-the-server-leaves-out) (async only) | ? | [yes](https://pypi.org/project/hypercorn/) | [yes](https://github.com/emmett-framework/granian) |
| Other app interfaces | any ASGI app | any ASGI app | any ASGI or WSGI app | [RSGI](https://github.com/emmett-framework/granian) (its native interface) |

### ASGI extensions

An [ASGI extension](https://asgi.readthedocs.io/en/latest/extensions.html)
is an optional feature that a server may implement.

| Extension | without-http | uvicorn | hypercorn | granian |
|---|---|---|---|---|
| `websocket.http.response` (denial response) | yes ([`ws_wire`](https://github.com/JoshKarpel/without/blob/1322eff96ae575c02ba0f057bba4edc4e7b0674d/packages/without_http/src/without_http/ws_wire.py)) | [yes](https://github.com/encode/uvicorn/pull/1916) | [yes](https://github.com/pgjones/hypercorn/blob/2ec3e0e6b1bcd97afc0ab8383d5afe298919771f/src/hypercorn/protocol/ws_stream.py) | [yes](https://github.com/emmett-framework/granian/issues/793) |
| `http.response.early_hint` (103) | yes, [both protocols](https://github.com/JoshKarpel/without/blob/1322eff96ae575c02ba0f057bba4edc4e7b0674d/packages/without_http/src/without_http/h11_wire.py) | no | [yes](https://github.com/pgjones/hypercorn/blob/2ec3e0e6b1bcd97afc0ab8383d5afe298919771f/src/hypercorn/protocol/http_stream.py) | [pending](https://github.com/emmett-framework/granian/issues/93) |
| `http.response.trailers` | no ([raises](https://github.com/JoshKarpel/without/blob/1322eff96ae575c02ba0f057bba4edc4e7b0674d/packages/without_http/src/without_http/server.py)); [#16](https://github.com/JoshKarpel/without/issues/16) | ? | [yes](https://github.com/pgjones/hypercorn/blob/2ec3e0e6b1bcd97afc0ab8383d5afe298919771f/src/hypercorn/protocol/http_stream.py) | [pending](https://github.com/emmett-framework/granian/issues/93) |
| `http.response.push` (HTTP/2 server push) | no; [#10](https://github.com/JoshKarpel/without/issues/10) | no HTTP/2 | [yes](https://github.com/pgjones/hypercorn/blob/2ec3e0e6b1bcd97afc0ab8383d5afe298919771f/src/hypercorn/protocol/http_stream.py) | [no, blocked upstream](https://github.com/emmett-framework/granian/issues/93) |
| `http.response.pathsend` | [declined](https://github.com/JoshKarpel/without/issues/4) (nothing below Python to hand the transfer to) | ? | ? | [yes](https://github.com/emmett-framework/granian/issues/82) |
| `http.response.zerocopysend` | [declined](https://github.com/JoshKarpel/without/issues/4) (same, plus `loop.sendfile` breaks h11's framing) | ? | ? | [declined](https://github.com/emmett-framework/granian/issues/93) (Rust/Python fd sharing) |
| `http.response.debug` | [declined](https://github.com/JoshKarpel/without/issues/4); the [spec](https://asgi.readthedocs.io/en/latest/extensions.html) says servers should not implement it | ? | ? | ? |
| `tls` | yes, on every TLS scope ([`tls_extension`](index.md#server)); `server_cert` and `cipher_suite` are `None`, which CPython's `ssl` cannot supply | ? | ? | [tracked](https://github.com/emmett-framework/granian/issues/788) |

An app is supposed to check the scope before it uses an extension.
The `without-http` scopes advertise exactly what each connection supports:

- `http.response.early_hint` on HTTP scopes.
  An HTTP/1.0 request doesn't get it, because
  [RFC 8297](https://datatracker.ietf.org/doc/html/rfc8297#section-2)
  forbids sending a `103` to a client that might read it as the final response.
- `websocket.http.response` on WebSocket scopes.
- `tls` on both, when the connection uses TLS.
- `http.response.trailers` only in the in-memory `asgi_client`,
  which can deliver trailers where the server can't.

An unsupported extension fails loudly.
If an app sends one of its messages anyway,
`send` raises `NotImplementedError` instead of dropping it.

#### Why the file-sending extensions are declined

`pathsend` and `zerocopysend` let a server send a file
without passing its bytes through Python.
A server written in Python has nothing faster to pass the work to:

- `loop.sendfile` is the only route to the kernel's own file copy,
  and it bypasses `h11`'s count of the bytes sent.
  The same conflict ended
  [uvicorn's attempt](https://github.com/Kludex/uvicorn/pull/1210).
- Reading the file and framing it here would be no faster
  than an app that streams the file itself.
  granian's `pathsend` also reads and streams in chunks
  rather than using the kernel's copy.

The app would still have to work out the `content-type` and `content-length`.
`without-asgi`'s [`file_response`](../without-asgi/index.md#streaming-a-file)
does all of this.

### Operations

| | without-http | uvicorn | hypercorn | granian |
|---|---|---|---|---|
| Multiprocess workers | [no, by position](#what-the-server-leaves-out) (a process manager's job) | [`--workers`](https://uvicorn.dev/settings/) | [`workers`](https://hypercorn.readthedocs.io/en/latest/how_to_guides/configuring.html) | [`--workers`](https://github.com/emmett-framework/granian), plus Rust runtime threads |
| Worker lifecycle (max requests, respawn) | [no, by position](#what-the-server-leaves-out) | [`--limit-max-requests`](https://uvicorn.dev/settings/) (+ jitter) | [`max_requests`](https://hypercorn.readthedocs.io/en/latest/how_to_guides/configuring.html) | [lifetime, max-RSS, respawn on failure](https://github.com/emmett-framework/granian) |
| Auto-reload for development | [no, by position](#what-the-server-leaves-out) (restart the process, for example with [`without-watch`](../without-watch/index.md)) | [`--reload`](https://uvicorn.dev/settings/) | [`use_reloader`](https://hypercorn.readthedocs.io/en/latest/how_to_guides/configuring.html) | [`--reload`](https://github.com/emmett-framework/granian) (extra) |
| Event loop choice | caller's (`asyncio.Runner(loop_factory=...)`, e.g. uvloop) | [`--loop`](https://uvicorn.dev/settings/) (uvloop) | [`worker_class`](https://hypercorn.readthedocs.io/en/latest/how_to_guides/configuring.html) (asyncio, uvloop, trio) | [`--loop`](https://github.com/emmett-framework/granian) (asyncio, rloop, uvloop, winloop) |
| TLS | any `ssl.SSLContext`; [`server_ssl_context` helper with ALPN](index.md#server) | [cert/key flags](https://uvicorn.dev/settings/) | [`certfile`/`keyfile`](https://hypercorn.readthedocs.io/en/latest/how_to_guides/configuring.html) | [cert/key flags, TLS 1.3 default](https://github.com/emmett-framework/granian) |
| Client certificates (mTLS) | via your `ssl.SSLContext` | [`--ssl-cert-reqs`, `--ssl-ca-certs`](https://uvicorn.dev/settings/) | [`verify_mode`, `ca_certs`](https://hypercorn.readthedocs.io/en/latest/how_to_guides/configuring.html) | [`--ssl-client-verify`, `--ssl-ca`, CRLs](https://github.com/emmett-framework/granian) |
| Proxy headers (`x-forwarded-*`) | unwritten; an ASGI middleware, [#76](https://github.com/JoshKarpel/without/issues/76) | [on by default, trusted-IP gated](https://uvicorn.dev/settings/) | [`ProxyFixMiddleware`](https://hypercorn.readthedocs.io/en/latest/how_to_guides/proxy_fix.html), shipped as ASGI middleware | ? |
| Access logging | [no, by position](#what-the-server-leaves-out) (an ASGI middleware the caller writes) | [yes](https://uvicorn.dev/settings/) | [`accesslog` + format](https://hypercorn.readthedocs.io/en/latest/how_to_guides/configuring.html) | [opt-in, custom format](https://github.com/emmett-framework/granian) |
| Static file serving | app-side: a [startup inventory](../without-asgi/index.md#serving-a-tree-of-assets) rather than a directory mount, with `Range`, conditional requests, and pre-compressed variants | no | no | [directory mount below Python](https://github.com/emmett-framework/granian) (`--static-path-mount`, `--static-path-route`) |
| Response compression | app-side ([`compress()` middleware](../without-asgi/index.md#negotiated-response-compression): brotli, zstd, and gzip, injectable coding table, RFC 9110 weights, [Heal The Breach padding](../without-asgi/index.md#compression-and-secrets) opt-in) | no; app-side ([Starlette's `GZipMiddleware`](https://starlette.dev/middleware/#gzipmiddleware), gzip only) | no; app-side | no; app-side ([precompressed _static_ files](https://github.com/emmett-framework/granian/pull/791) proposed) |
| Metrics | live [`in_flight` count on the `Server` value](index.md#server); [no exporter, by position](#what-the-server-leaves-out) | no | ? | [Prometheus exporter](https://github.com/emmett-framework/granian) |
| Graceful shutdown | no; leaving the `serving` block [cancels open connections](index.md#server), [#119](https://github.com/JoshKarpel/without/issues/119) | [`--timeout-graceful-shutdown`](https://uvicorn.dev/settings/) | [`graceful_timeout`](https://hypercorn.readthedocs.io/en/latest/how_to_guides/configuring.html) | [kill timeout](https://github.com/emmett-framework/granian) |

#### Response compression

None of these servers compresses responses itself.
Compression depends on the response's media type
and the request's `accept-encoding`, not on the socket,
and an app often wants it only on some routes.
ASGI defines no extension for it either.
That makes it a job for middleware,
so `compress()` is in `without-asgi` rather than in this server.

Implementations differ in how much of
[RFC 9110 §12.5.3](https://datatracker.ietf.org/doc/html/rfc9110#section-12.5.3)
they follow:

- **Choosing an encoding.**
  Starlette, Django, BlackSheep,
  and aiohttp look for a substring or a word in the raw header.
  They pick gzip even for `gzip;q=0`, ignore `identity;q=0`,
  and never rank by weight.
  aiohttp picks in the order its `ContentCoding` declares,
  so a browser that offers `gzip, deflate, br` gets deflate.
  [`negotiate_coding`](../without-asgi/reference.md) follows the whole section,
  and it is a pure function that you can test by itself.
- **`Vary: Accept-Encoding`.**
  Django always adds it.
  Starlette omits it on responses below its size threshold.
  BlackSheep never sets it.
- **BREACH.**
  Of those four, only Django mitigates it,
  with the Heal The Breach padding that `max_random_bytes` controls.
  `PADDED_COMPRESSORS` does the same here, for zstd as well as gzip.

#### Static files

granian serves a directory below Python, without calling the app.
Nothing here can match that.
Its documentation doesn't say
whether it handles `Range` or conditional requests.

`without-asgi`'s helpers run in the app instead, so they work under any server,
and they can respond with a `404` before a status has been sent.
They also differ in how they find a file.
A directory mount builds a path from the request,
which has caused many path traversal vulnerabilities.
An [`Inventory`](../without-asgi/index.md#there-is-no-directory-traversal)
lists the files once at startup, and a request only selects from that list.
That has two more benefits:

- A `304` comes from memory, with no system call.
- Compressed files are held as bytes, so a `Range` request on one works.
  Compressing during the response can't support that.

The cost is that the files must not change while the process runs.
A development server has to rebuild the inventory to pick up an edit.

### Limits and robustness

| | without-http | uvicorn | hypercorn | granian |
|---|---|---|---|---|
| Accept backlog | [`max_pending_connections`](index.md#server) | [`--backlog`](https://uvicorn.dev/settings/) (2048) | [`backlog`](https://hypercorn.readthedocs.io/en/latest/how_to_guides/configuring.html) (100) | [`--backlog`](https://github.com/emmett-framework/granian) (1024) |
| Concurrency limit with shedding | [`limit_concurrent_requests`](index.md#server) app middleware (503); no transport-level shed for third-party apps, [#20](https://github.com/JoshKarpel/without/issues/20) | [`--limit-concurrency`](https://uvicorn.dev/settings/) (503) | ? | [`--backpressure`](https://github.com/emmett-framework/granian) (pauses accept loop) |
| Idle / keep-alive timeout | [`idle_timeout`](index.md#server), off by default, also bounds slowloris and idle WebSockets | [`--timeout-keep-alive`](https://uvicorn.dev/settings/) (5 s) | [`keep_alive_timeout`](https://hypercorn.readthedocs.io/en/latest/how_to_guides/configuring.html) (5 s) | [HTTP/2 keep-alive tuning](https://github.com/emmett-framework/granian) |
| Drain bound on connection close | [`close_timeout`](index.md#server) (5 s), per connection and on every close: past it the transport is aborted, so a peer that stops reading cannot hold a descriptor or a shutdown | only shutdown-scoped ([`--timeout-graceful-shutdown`](https://uvicorn.dev/settings/), unset by default) | only shutdown-scoped ([`graceful_timeout`](https://hypercorn.readthedocs.io/en/latest/how_to_guides/configuring.html)) | only process-scoped ([`--workers-kill-timeout`](https://github.com/emmett-framework/granian), off by default) |
| Request body cap | [`limit_request_body`](index.md#server) app middleware (413) | ? | ? | ? |
| Request line + header cap | [`max_incomplete_event_bytes`](index.md#server) (HTTP/1.1, 16 KiB) and [`max_header_list_bytes`](index.md#server) (HTTP/2, 64 KiB) | [`--h11-max-incomplete-event-size`](https://uvicorn.dev/settings/) | [`h11_max_incomplete_size`](https://hypercorn.readthedocs.io/en/latest/how_to_guides/configuring.html) | [header size options](https://github.com/emmett-framework/granian) |
| HTTP/2 stream and frame tuning | [`max_concurrent_streams`, `max_header_list_bytes`, flow-control-bounded body buffering](index.md#server) | no HTTP/2 | [stream, header-list, and frame size options](https://hypercorn.readthedocs.io/en/latest/how_to_guides/configuring.html) | [window, stream, and frame size options](https://github.com/emmett-framework/granian) |
| Rapid Reset mitigation (CVE-2023-44487) | [`max_stream_resets`](index.md#server), reset cancels the app task | no HTTP/2 | ? | ? |
| WebSocket message cap | [`max_websocket_message_bytes`](index.md#server) | [`--ws-max-size`](https://uvicorn.dev/settings/) (16 MB) | [`websocket_max_message_size`](https://hypercorn.readthedocs.io/en/latest/how_to_guides/configuring.html) (16 MiB) | ? |

#### Server settings and app middleware

If you're planning a deployment, start with the operations table.
Workers, reloading, proxy headers, and access logs are all things it needs,
and with `without-http` you supply them yourself
([what the server leaves out](#what-the-server-leaves-out)).

The limits table shows a difference in design.
The other servers make request limits a server setting,
so a limit protects only the apps on that server.
Here `limit_concurrent_requests` and `limit_request_body` are middleware,
so they stay with the app under any server, including uvicorn.
hypercorn does the same for proxy headers with `ProxyFixMiddleware`.

The cost is that middleware protects only an app you build with it.
If you host a complete third-party app, such as one written with FastAPI,
there is no `without-asgi` handler to wrap.
uvicorn's `--limit-concurrency` covers that case and `without-http` doesn't
([#20](https://github.com/JoshKarpel/without/issues/20)).

### What the server leaves out

These are deliberate, and each has a cost.
The client has [its own list](#what-stays-absent).

- **No worker processes, and no worker lifecycle.**
  One `serving` call is one process.
  Running several, restarting one that dies,
  and replacing one that has grown too large are jobs for a process manager.
  gunicorn already does them, and you can replace it without changing the server.
  The cost is that your deployment needs that process manager,
  where another server would take a `--workers` flag.
- **No auto-reload.**
  Restart the whole process instead,
  for example with [`without-watch`](../without-watch/index.md).
  Reloading modules inside a running process
  leaves old closures and lifespan state behind,
  and the bugs that follow are hard to trace.
  The cost is the app's startup time on every edit.
  If that is too slow, make startup faster.
- **No WSGI.**
  A WSGI app is synchronous.
  Hosting one needs a thread pool and a second concurrency model,
  without streaming request bodies, WebSockets, or a lifespan.
  The cost is that a Flask app, or a synchronous Django app,
  needs its own server or an adapter that you choose.
- **No metrics exporter.**
  The server exposes live values, and you send them wherever you like:
  Prometheus, OpenTelemetry, a log line, or a test assertion.
  `Server.in_flight` is the only one so far.
  The benefit is that the server depends on no telemetry library.
  The cost is that you write the few lines that read the value on a timer.
- **No access logging.**
  You can write it as an ASGI middleware,
  and `without-logging` can build the record.
  Which headers to log, what to redact,
  and which format to use depend on your deployment,
  and a shipped version would need an option for each.
  The cost is that every project writes its own, slightly differently.

Proxy headers are the exception.
A middleware for them ([#76](https://github.com/JoshKarpel/without/issues/76))
is marked `unwritten` rather than left out.
The difference is what happens when someone writes it slightly wrong.
A bad log line is only a bad log line.
A proxy-header middleware that trusts every sender
lets a client forge its own address.
