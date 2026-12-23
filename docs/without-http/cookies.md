# Cookies

The client keeps cookies in a `CookieJar` that you create.
The `cookies(jar)` middleware sends the jar's cookies with each request
and stores the ones that responses set.
This page covers which cookies a jar stores, when it sends them,
and when they expire.
For how middleware fits together,
see [Client middleware](index.md#client-middleware).

## The jar is a value you own

Two requests share cookies exactly when they share a jar.
How connections are pooled makes no difference.
The usual arrangement is one jar per user session,
however many sessions share one `ConnectionPool`.

```python
from without_http import ConnectionPool, CookieJar, cookies, follow_redirects, request, stack

jar = CookieJar()
async with ConnectionPool() as pool:
    client = stack(follow_redirects(), cookies(jar))(pool)
    async with request(client, "GET", url) as (head, body):
        ...
```

Put `cookies` _after_ `follow_redirects` in the `stack`, as above.
Each redirect then sends the jar's cookies and stores any new ones.

## Two ways in: `store` and `add`

- `store` reads `Set-Cookie` headers from a response.
  The middleware calls it for you.
  A response is untrusted, so `store` applies the [checks](#origin-guards-store-only) below.
- `add(name, value, domain=...)` adds a cookie you already have,
  such as a session token or a test fixture.
  You vouch for that cookie, so `add` skips the checks.

A new cookie replaces an earlier one with the same domain, path, and name.

## Matching

The jar sends a cookie only when the host, path, and transport all match:

- **Host.**
  A cookie set without a `Domain` is _host-only_:
  it goes only to the exact host that set it.
  A cookie with `Domain=example.com` goes to that host
  and to every subdomain, such as `api.example.com`.
  A cookie you `add` is host-only unless you pass `subdomains=True`.
- **Path.**
  A cookie goes to its own `Path` and to paths below it.
  `Path=/app` matches `/app` and `/app/x`, but not `/application`.
  A cookie set without a `Path` gets the directory of the request that set it:
  the request path up to its last `/`.
- **Transport.**
  A `Secure` cookie goes only to `https` URLs.

When several cookies match, the longest `Path` comes first,
as [RFC 6265](https://datatracker.ietf.org/doc/html/rfc6265#section-5.4) specifies.

## Origin guards (`store` only)

`store` refuses a cookie that the response had no right to set:

- **Domain scope.**
  A response may set a cookie only for its own host or a parent domain
  ([RFC 6265 §5.3](https://datatracker.ietf.org/doc/html/rfc6265#section-5.3)).
  `evil.example` can't set a cookie for `victim.com`.
- **Bare domains.**
  A `Domain` without a dot, such as `com` or `localhost`, is refused.
  Otherwise one site could set a cookie for every site under `com`.
- **`Secure` over cleartext.**
  A `Secure` cookie from an `http` response is dropped.
  Otherwise an attacker on the cleartext connection could plant a cookie
  that the client would later send over TLS.

The jar doesn't check
the [public suffix list](https://publicsuffix.org/).
A `Domain` such as `co.uk` is shared by unrelated sites,
and the jar accepts it from any host under it.

## Expiration

The jar never sends an expired cookie.
It checks each cookie's expiry on every request,
and it removes expired cookies each time it stores a response,
so a long-lived jar doesn't fill up with dead ones.

### From a `Set-Cookie` response

| Attribute | Effect |
| --- | --- |
| `Max-Age` of zero or less | Removes the matching cookie. |
| `Expires` in the past | Removes the matching cookie. |
| `Expires` in the future | The cookie expires at that time. |
| A positive `Max-Age` | The cookie has no expiry. |

`Max-Age` takes precedence, so `Expires` is ignored when both are present.

!!! warning "A positive `Max-Age` doesn't expire"
    The jar keeps such a cookie for as long as the jar exists.
    Only a future `Expires` sets an expiry.

### On a hand-seeded cookie

`add(..., expires=...)` accepts any `datetime`.
A naive one is treated as UTC, and an aware one is converted to UTC.
Every stored expiry can then be compared with the jar's clock,
where a naive value would raise a `TypeError`.

### Test expiry without waiting

The jar reads the time from a clock you can replace,
so a test can move time forward without sleeping.
