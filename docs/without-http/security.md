# Security

This page covers two security decisions in `without-http`:
how each side closes a connection after an early response,
and which settings bound the work that a peer can cause.
Two related topics have their own pages:
[which cookies a client accepts](cookies.md#origin-guards-store-only)
and [the server's resource bounds](index.md#resource-bounds).

## Early responses and connection close

A server often has to respond _before_ it has read the whole request body.
It might send a `413` for an oversized upload, a redirect,
or an authentication error.
Closing the connection afterward can lose that response.

### The reset hazard

If a socket is closed while data from the peer is still unread,
the operating system sends a TCP `RST` instead of a `FIN`.
The `RST` can overtake a response that the server has already written.
The client then gets `ECONNRESET` on its next read
and never sees the response.

Whether this happens depends on timing and on the platform.
It shows up mostly on BSD-derived systems, including macOS,
so it can pass on one CI runner and fail on another.

The server and the client each avoid it independently.
Neither relies on the other to behave.

### Server: lingering close

The HTTP/1.1 server uses a _lingering close_ in two cases:
after a response to a request whose body it hasn't fully received,
and after it rejects a malformed request.
`_lingering_close` in `server.py` does this:

1. It closes the write side, which sends a `FIN`.
   A correct client stops sending and reads its response.
2. It reads and discards incoming data for up to 500 ms.
3. It closes the connection, even if more data is coming.

nginx's
[`lingering_close`](https://nginx.org/en/docs/http/ngx_http_core_module.html#lingering_close)
and `closeWriteAndWait` in Go's `net/http` do the same,
and 500 ms is Go's `rstAvoidanceDelay`.

The server doesn't read until the client finishes.
If it did, a slow or endless upload could hold the connection open forever,
which would be a denial-of-service vector.
A client that keeps sending past the window gets the `RST`
it would have received anyway.

Two limits remain, and nginx and Go have them too:

- TLS can't close only one direction.
  Over TLS the server skips the `FIN` and relies on the 500 ms window.
- A client behind a TLS-terminating proxy never sees the `FIN`,
  because the proxy holds a separate TCP connection to that client.

HTTP/2 doesn't have this problem.
It signals an early end inside the protocol, with `RST_STREAM` or `GOAWAY`,
so an early response doesn't depend on a TCP close.

### Client: stop sending when the peer closes

The client sends the request body while it reads the response
(see [duplex streaming](index.md#duplex-and-bidirectional-streaming)).
When an HTTP/1.1 server closes its side of the connection,
the client stops sending the body.
If it kept writing, the socket could be reset,
and the reset could discard the response that the client is reading.

The signal is the server's `FIN` (`reader.at_eof()`),
_not_ the arrival of a response head.
In a duplex exchange, a response can start
while the request body is still legitimately being sent.

A connection whose request body wasn't fully sent is never reused.
The code that reads the response reports how the request ended.

## Bounding work the caller controls

Two more settings turn a peer's or caller's behavior
into an error you can handle instead of unbounded resource use:

- **Client timeouts.**
  A stalled server becomes a typed error,
  if you set a [timeout](index.md#timeouts) for that phase.
  None are set by default.
- **Request limits on the server.**
  The server doesn't cap open connections.
  To cap requests that run at once,
  wrap your HTTP handler in `limit_concurrent_requests`.
  It responds with a `503` instead of queueing without limit.
