# Server-Sent Events

[Server-Sent Events](https://html.spec.whatwg.org/multipage/server-sent-events.html)
(SSE) lets a server push events to a client over an ordinary HTTP response.
Unlike WebSockets, it has no handshake and no upgrade.
The response body stays open, and carries text in a
[line-based format](https://html.spec.whatwg.org/multipage/server-sent-events.html#event-stream-interpretation)
with the media type `text/event-stream`.
If you point `curl` at an SSE endpoint, it prints events as they arrive.

This page covers the format, sending and receiving it,
and what to watch for in deployment.
To reconnect a dropped stream and resume it, use
[`subscribe`](../without-http/index.md#server-sent-events) in `without-http`.

Everything here works without a socket.
`encode_event` turns one event into bytes,
and `parse_events` turns a `Stream[bytes]` into a `Stream[ReceivedEvent]`.
An app under uvicorn can therefore send events
without installing `without-http`,
a client can parse them out of any byte stream,
and tests can compare byte strings.
Both functions are pure.
Only [`with_heartbeat`](#heartbeats) isn't, because it reads a clock.

## Four kinds of frame

An event stream is a sequence of **frames**, each ended by a blank line.
Only four kinds of frame mean anything,
and `ServerSentEvent` is the union of them:

```python
type ServerSentEvent = Event | Comment | Retry | Checkpoint
```

| Frame | Wire | Effect on the peer |
|---|---|---|
| `Event(data, type="message", id=None)` | `event:`, `id:`, `data:` | dispatches an event |
| `Comment(text)` | `:text` | nothing; keeps the connection warm |
| `Retry(after)` | `retry: 30000` | sets the reconnection time |
| `Checkpoint(id)` | `id: 42` | advances the resumption point, delivering nothing |

A single type with optional fields would also allow frames that do nothing.
A frame with an `event:` and no `data:` delivers nothing,
and the peer discards its type.
Keeping the kinds separate loses nothing,
since one frame carrying several of these fields
means the same as sending them one after another.

Only `Event` delivers anything, so its `data` is required.
`Event(data="")` is a real event carrying an empty string.

## Sending frames

`event_stream` turns a stream of frames into the outbound events
that a handler yields.
That is the same type [`file_response`](index.md#streaming-a-file) returns,
and `without-web` accepts it as a `Reply`:

```python
from without_async import Milliseconds
from without_asgi import Checkpoint, Comment, Event, Retry, ServerSentEvent, event_stream


async def progress(job: Job) -> AsyncIterator[ServerSentEvent]:
    yield Retry(Milliseconds(30_000))
    async for step in job.steps():
        if step.filtered:
            yield Checkpoint(step.cursor)  # skipped, but do not replay it
        else:
            yield Event(data=json.dumps(step.as_payload()), type="step", id=step.cursor)
    yield Event(data="done", type="complete")


def route(state: State, scope: HttpScope) -> HttpHandler:
    return lambda inputs: event_stream(progress(state.job))
```

Each frame becomes one `ResponseBody` with `more_body=True`.
You can rely on this:
the server flushes at each chunk, so a frame never waits in a buffer here.

### How `Event` differs from `ReceivedEvent`

You send an `Event`, and the parser gives you a `ReceivedEvent`.
Their fields match except for `id`:

- **`id` is `str | None` when sending, and `str` when received.**
  `None` sends no `id:` line,
  which leaves the peer's resumption point where it was.
  `""` sends an empty one, which clears it.
  The parser has no such choice to report,
  only the resumption point the stream is currently at.
- **`type` is `str` in both, and defaults to `"message"` when sending.**
  The format can't distinguish a missing `event:` line from `event: message`
  or an empty `event:`.
  The encoder writes no line for the default.

`Retry` and `Checkpoint` are the same type in both directions.
Each has one required field,
so a parser that forgot to set it would fail instead of using a default.

### Heartbeats

A proxy, a load balancer, or a NAT table might close a connection
that has been idle for 30 to 60 seconds.
The client then sees only a dropped stream.
`with_heartbeat` prevents this
by inserting a frame when the stream has been silent for too long:

```python
from without_asgi import event_stream, with_heartbeat

return event_stream(with_heartbeat(progress(job)))
```

The interval, `every`, is 15 seconds by default,
and restarts whenever a frame goes out.
A busy stream therefore sends no heartbeats.
Merging in a fixed-rate `ticks` stream would add a frame every interval,
however much real traffic there was.

The default heartbeat is an empty `Comment()`, which is three bytes.
A comment is the only frame that every conformant client ignores:
it delivers no event, and the parser keeps nothing from it.
To send something else, pass `beat`.
A `Checkpoint`, for example, also records a resumption point:

```python
with_heartbeat(events, every=timedelta(seconds=20), beat=Checkpoint(cursor))
```

`with_heartbeat` waits for the source's next event in a task of its own,
so the wait continues when the interval passes.
A timeout around `anext` would cancel the wait,
and lose whatever the source was about to produce.

Closing the generator cancels that task and closes the source.
`event_stream` also closes the stream it reads.
In the example above, closing the response closes `with_heartbeat`,
which closes `progress(job)`, without waiting for garbage collection.

## Receiving events

`parse_events` reads the byte stream of a response body:

```python
from without_asgi import parse_events
from without_http import request

async with request(client, "GET", url) as (head, body):
    async for event in parse_events(body):
        print(event.type, event.data)
```

The parser follows the specification, in which nothing is a parse error:

- **Invalid UTF-8 is replaced.**
  If it raised an error, a hostile producer could stop its consumers.
- **One leading byte order mark is removed,** and only one.
- **Chunk boundaries don't matter.**
  A multi-byte character or a CRLF pair split across two chunks
  parses as if it had arrived whole.
- **Unknown fields, comments, and malformed values are ignored.**
  A producer can add a field without breaking older consumers.
  A `retry:` too large to be a duration counts as malformed.

### Reading directives too

`parse_events` yields only `ReceivedEvent`, which is all most consumers want.
`parse_events_with_directives` yields the `Received` union,
which adds the two frames that change a client's state
without delivering anything:

```python
type Received = ReceivedEvent | Retry | Checkpoint
```

`Received` has no `Comment`,
since the specification says to ignore a comment on receipt.
[`ResponseBody`'s trailers](../without-http/index.md#trailers)
are split in the same way:
the common case has a simple iterator, and a second one yields everything.

### Three rules that are easy to miss

If you write your own reconnecting loop, it depends on all three:

- **The last event id persists across events and across connections.**
  An event whose frame had no `id:` reports the last id the stream set.
  After a reconnect, that starts as the id the connection resumed from.
  Both parsers take it as `last_event_id`,
  and [`subscribe`](../without-http/index.md#server-sent-events)
  passes it for you.
  If the parser started from an empty id instead,
  the first event without one would report `""`.
  A consumer that stored that would replay the feed from the beginning.
- **`retry:` belongs to the stream, not to an event.**
  A frame carrying only `retry:` delivers no event.
  If the value were a field on the next event,
  it would be lost whenever a producer sent it alone.
- **An `id:` with no data still moves the resumption point.**
  The specification sets the last event id
  before it checks for an empty data buffer.
  A producer sends such a frame after skipping work you asked not to see,
  and a consumer that ignores it replays from before the skip.

## Values that cannot be spelled

### Newlines in `data`

If `data` contains a newline, the encoder splits it across several `data:` lines,
and the peer joins them again.
No payload can therefore forge a second event.
A hand-written `f"data: {payload}\n\n"` doesn't have this protection:
a payload containing `\n\nevent: admin\ndata: escalate`
becomes a whole extra event there, and arrives as plain text here.

The peer always joins with a line feed,
so a `\r\n` or a lone `\r` inside `data` arrives as `\n`.
If the difference matters, normalize the text before sending,
or put a format such as JSON inside `data`.

### Newlines in `type` and `id`

The format can't carry a newline in `type` or `id`,
since it would end the field and let the value forge another.
`Event` and `Checkpoint` therefore raise `ValueError` when you construct them.
The error appears where the frame is built,
and not halfway through a stream whose headers have already been sent.

### Ids that can't make the round trip

After a reconnect, the client sends the id back in a `Last-Event-ID` header.
An `id` must therefore also be a legal header value that arrives unchanged.
Two more kinds of id raise `ValueError`:

- **A control character** isn't legal in a header value,
  so no reconnect could send the id.
- **A leading or trailing space** is legal,
  but header parsers strip it.
  A client that meant `abc ` would resume from `abc`.
  Spaces inside the id are fine.

The parser applies the same rules, and ignores an `id:` that breaks them.
The specification ignores only an id containing `NUL`.
Both sides are strict because the other end might be someone else's code.
An id this library refuses to send can't break their consumer,
and an id it refuses to accept can't break its own reconnect.

Ignoring an id costs a replay from an older one.
Accepting it would be worse:
an altered id resumes from a point neither side chose,
and an illegal one ends the subscription.

### Reconnection times

`Retry` takes [`Milliseconds`](../without-async/index.md#durations-that-cross-an-integer-boundary-without_asyncdurations)
rather than a `timedelta`, because the line carries whole milliseconds.
A `timedelta` of half a millisecond would be truncated to `retry: 0`,
which means "reconnect immediately".
`subscribe` waits at least `MINIMUM_RECONNECT` whatever it is told,
but a browser's `EventSource` follows the instruction.
`Retry(Milliseconds(0))` is still allowed, for a sender that means it.

`Retry` also refuses a value too long for this library's own parser,
which ignores a `retry:` of more than 16 digits.

## What to watch in deployment

### A proxy that buffers the stream

If anything between the app and the client buffers responses,
the client gets events in batches, or all of them at the end.
Nothing reports an error.

nginx buffers proxied responses by default.
Turn that off for this response with a header:

```python
event_stream(events, headers=((b"x-accel-buffering", b"no"),))
```

`event_stream` doesn't send that header itself,
because it is a deployment choice about one vendor's proxy.

The header might not be enough.
Anything that needs the whole body will buffer it again,
such as a CDN, or an ETag middleware that hashes the response.
Before version 1.29.7, nginx also defaulted to HTTP/1.0 for upstream requests,
which has no chunked coding to stream with,
so set `proxy_http_version 1.1` there.
Test the stream through the real chain of proxies.

### The `connection` header

Much SSE advice says to send `connection: keep-alive`.
`event_stream` doesn't.
It is already the default in HTTP/1.1, and is forbidden in HTTP/2 and HTTP/3.

### Compression

[`compress`](index.md#negotiated-response-compression)
leaves event streams unencoded by default.
Each event would be encoded with reference to every event before it,
so an attacker who can inject one event could read the length of the next.
See [what gets compressed](index.md#what-gets-compressed).

### Concurrency limits

Each open stream holds a connection, a task, and a generator
until the client leaves.
`limit_concurrent_requests` counts it for all of that time,
so enough streams fill the limit and block ordinary requests.
Give an SSE route its own limit instead of sharing the global one.

Browsers also limit the connections to one origin, to six under HTTP/1.1.
HTTP/2 avoids that limit.

### Untrusted resumption points

`Last-Event-ID` is request input that an attacker controls.
Your app passes it to whatever resumes the stream,
such as an offset, a cursor, or a query.
Parse it as you would any other input.

### Cookies

An SSE endpoint is a `GET` that can carry cookies,
since `EventSource` sends them when `withCredentials` is set.
CORS stops an attacker's page from reading the response,
but doesn't stop the request.
Make sure that connecting has no side effects,
or require a credential that a browser won't attach by itself.

### Unbounded events

A producer can send `data:` lines forever
without the blank line that completes the event.
The parser then buffers them until the process runs out of memory.
If the producer might be hostile or broken, pass `max_event_size`.
It limits the characters held for the event being assembled,
and the parser raises `ValueError` past the limit.

It is off by default, since you don't need it for a producer you operate.
It counts what is held and not what has been read,
so heartbeats never reach it however long the stream runs.
