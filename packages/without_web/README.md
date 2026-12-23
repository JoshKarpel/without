# without-web

An opinionated HTTP and WebSocket router for [`without-asgi`](../without_asgi).

`without-asgi` ships no router, only scope and event parsing
and tools for composing handlers.
`without-web` adds t-string path patterns with typed parameters,
typed request extraction, 405 responses distinct from 404s, mounting,
scoped middleware, exception handlers, reverse routing (`url_for`), and OpenAPI.

The two packages meet at one type.
`Router.dispatch` is an `HttpRouter[T]`,
which is what `make_asgi_app(http=...)` accepts,
so you can use a different router, or none, with the rest of `without-asgi`.

```python
import json

from without_asgi import Response, make_asgi_app
from without_web import INT, Router, get, path_param

uid = path_param("id", INT)  # one token: a pattern segment AND a typed read


@get(t"/users/{uid}", uid)  # t-string pattern; `@get` returns a Route value
async def show_user(state, user_id: int):  # user_id is an int, no `assert isinstance`
    body = json.dumps({"id": user_id}).encode()
    return Response(status=200, headers=((b"content-type", b"application/json"),), body=body)


router = Router(routes=(show_user,), fallback=not_found)
app = make_asgi_app(lifespan, http=router.dispatch)
```

Matching is a pure walk of an immutable trie,
so the tree's structure decides precedence and tells a 405 from a 404.
Each input is parsed into a typed value before the handler runs,
and the token that parses it also carries its schema.
`openapi` merges those schemas into a document.
The application chooses its own encoding,
so the router ships no `json_response` helper.

The [`without-web` guide](https://without.help/without-web/)
covers patterns, extractors, streaming input, mounting, middleware,
exception handlers, reverse routing, OpenAPI, and WebSocket routing.
The [API reference](https://without.help/without-web/reference/)
lists everything the package exports.
