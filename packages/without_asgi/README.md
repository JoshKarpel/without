# without-asgi

`without-asgi` turns an [ASGI](https://asgi.readthedocs.io/) application's
`receive` and `send` callables into typed event streams, and back again.
It parses the raw event dicts a server sends into typed values,
and encodes typed values into the dicts a server expects.
It exposes `receive` as a `Stream` and `send` as a `Sink`.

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

`make_asgi_app(lifespan, http=..., websocket=...)` does this wiring for you.
It runs the lifespan protocol,
and connects each connection's `receive` and `send`
to the `Processor` that your router selects.

Routing and handlers are yours to write:

- `without_asgi.routing` has the parts for building a router:
  `Middleware`, `stack`, `wrap`, and `buffered`.
- [`without-web`](../without_web) is a complete router.
  It connects to this package only through the `HttpRouter` type.

The middleware that ships here works under any router and any server.
It limits concurrency and body size, and compresses responses
(`without_asgi.compression`).

The package also has the opposite functions, which a server needs.
[`without-http`](../without_http) uses them to run any ASGI app.

The [`without-asgi` guide](https://without.help/without-asgi/) covers all of this,
along with serving files and Server-Sent Events.
The [API reference](https://without.help/without-asgi/reference/)
lists every name.
