# without-http

`without-http` is an ASGI server and an HTTP client, both built on `asyncio`.
The server owns the socket and the HTTP wire protocol, and it runs any ASGI app.
[`without-asgi`](../without_asgi) covers the app's side of that interface.

```python
from without_async import sleep_forever
from without_asgi import make_asgi_app
from without_http import ConnectionPool, request, serving

app = make_asgi_app(lifespan, http=router.dispatch, websocket=sockets.dispatch)

async with serving(app, host="127.0.0.1", port=8000):
    await sleep_forever()  # run until cancelled

async with ConnectionPool() as pool:
    async with request(pool, "GET", "http://127.0.0.1:8000/items") as (head, body):
        assert head.status == 200
        data = await body.read()
```

The server supports HTTP/1.1, HTTP/2, WebSockets over HTTP/1.1, and TLS.
[`h11`](https://h11.readthedocs.io/),
[`h2`](https://python-hyper.org/projects/h2/),
and [`wsproto`](https://python-hyper.org/projects/wsproto/)
handle the protocols, and `without-http` handles the I/O.

A client is a function from a request to a response.
`ConnectionPool` is the client that uses the network.
It pools connections, sends concurrent HTTP/2 requests over one connection,
and streams bodies in both directions.
Redirects, cookies, authentication, and compression are middleware
that you combine with `stack`.

`without_http.testing` has clients that work without a socket.
One responds from a function, one calls an ASGI app directly,
and one runs the real wire protocols in memory.

- The [guide](https://without.help/without-http/) covers the server and the client.
- The [API reference](https://without.help/without-http/reference/)
  documents every name.
- [Alternatives](https://without.help/without-http/alternatives/)
  compares the client with httpx, aiohttp, and niquests,
  and the server with other ASGI servers.
