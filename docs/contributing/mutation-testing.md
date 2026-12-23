# Mutation Testing

Coverage shows that a line ran.
It doesn't show that any test would fail if the line were wrong.
Mutation testing does:
[`mutmut`](https://mutmut.readthedocs.io/) edits the source
(`if a` becomes `if not a`, `+` becomes `-`, `1` becomes `2`)
and reruns the tests against each edit.

An edit that the tests still pass against is a **survivor**.
It is one of two things:

- A hole in the tests.
- An **equivalent mutant**: an edit that changes no observable behavior,
  so no test could catch it.

The goal for each package is zero survivors that aren't equivalent.
This page explains how to run mutmut here, which survivors are equivalent and why,
and how to write a test that kills a mutant.

## Running it

Run it through the recipe, one package at a time:

```console
$ just mutate without-dag            # run every mutant
$ just mutate without-dag results    # list survivors from the last run
$ just mutate without-dag browse     # interactive TUI
```

`just mutate-all` does the same for every package,
and ends with a table of which ones passed.

The recipe writes mutmut's `setup.cfg` for each run.
Comments in the [`justfile`](https://github.com/JoshKarpel/without/blob/1322eff96ae575c02ba0f057bba4edc4e7b0674d/justfile)
explain each setting.

### Rerunning after adding tests

Delete the cache before you rerun to confirm that new tests kill a survivor:

```bash
rm -rf packages/without_dag/mutants
```

mutmut stores each mutant's result in `mutants/<source path>.meta`,
and skips a mutant whose source hasn't changed.
Tests aren't part of that key.
If you only added tests,
the next run replays the old results in a few seconds
and lists the same survivors.

`mutmut show` reads the same directory,
so save any diffs you need before you delete it.

### Packages with no mutants

A package that only passes calls through gives mutmut nothing to edit.
mutmut exits with an error in that case, and no setting changes that.
The recipe reports success for a run that mutated zero files.
A run that builds mutants but leaves them uncovered still fails,
because that is a hole in the tests.

## What the recipe keeps out of the results

Some equivalent mutants never appear,
because the recipe or the code keeps mutmut from generating them.

### Match-case drops

mutmut mutates a `match` by dropping one `case` at a time.
Every closed `match` here ends in an arm that valid input can't reach:

```python
match event:
    case HttpResponseStart(...): ...
    case HttpResponseBody(...): ...
    case _ as unreachable:
        assert_never(unreachable)
```

Dropping that arm would be equivalent.
The recipe's `do_not_mutate_patterns` matches both of its lines,
so mutmut neither drops the arm nor edits the call inside it.

Another arm can be equivalent to drop
if input that falls past it is handled the same way,
such as a trailing `case` whose body is a bare `continue`.
Delete that arm if you can.
If you can't, put `# pragma: no mutate` on its `case` line.

### Codec-name case swaps

Codec lookup ignores case, so `"ASCII"` encodes the same bytes as `"ascii"`.
A codec name written at each `.encode` call would leave a survivor per call.

mutmut mutates only the bodies of functions and methods.
The modules that encode for the wire therefore name each codec once,
in a constant at module level (`_ASCII = "ascii"`),
and mutmut never edits it.
The argument at each call is still mutated, to `None`,
and any test that runs the call kills that mutant.

`without-site`'s `compress` writes `"ascii"` inside two functions,
and leaves one survivor for each.

### What this hides

A constant at module level is copied into the mutated source unchanged.
Most of the SQL in the two SQL stores is in such constants,
and so is every Lua script in `without-durability-redis`.
A store's mutation score therefore says nothing about the SQL or Lua it runs.
The suite in `packages/integration` covers those,
by running the same workflows against each real store.

## Equivalent-mutant categories

A survivor that isn't a hole in the tests falls into one of these categories.
Each one says why no test can kill it.

### `suppress()` of a subclass alongside its base

`without-http`'s HTTP/2 code guards several defensive operations like this:

```python
with suppress(h2.exceptions.ProtocolError, h2.exceptions.StreamClosedError):
    ...
```

`StreamClosedError` is a subclass of `ProtocolError`,
so `suppress(ProtocolError)` already catches it.
Dropping `StreamClosedError`, or replacing it with `None`,
leaves the set of caught exceptions unchanged.

Dropping the _base_ matters only if some other `ProtocolError` is raised inside.
These blocks wrap a stream reset, a bad-request response, or a data
acknowledgement, which raise only on a stream that is already failing.
A test can't reach that state deterministically.

### Boolean / sentinel / sort-key equivalents

If a value is read only for its truthiness, then `False` and `None`
behave the same:

```python
# without-web/router.py: multi_segment is only read as `not multi_segment`, so None == False
def _render_value(..., *, multi_segment: bool) -> str:
    if not multi_segment and "/" in rendered:   # mutant: multi_segment=False -> None, both falsy
        ...
```

If a value is only a sort key, any change that keeps the order is equivalent:

```python
# without-web/trie.py: used only as `sorted(..., key=_precedence)`
def _precedence(item) -> int:
    return 1 if converter == STR else 0  # mutant: 1 -> 2. Values are {0, STR}; 0 < 2 orders
    # identically to 0 < 1, so the sort result is unchanged
```

The others in this category:

- **`without-http`:**
  `authority = b""` as `None`, where it is only read as `if authority`.
  `request_done = True` and `more_body=False` as `None`,
  where each feeds only an `if`.
  `_with_release`'s `fully_read = False` as `None`,
  which reaches only `if not fully_read` and a boolean conjunction.
- **`without-http`'s in-memory `_PipeTransport`:**
  `_closing`, `_paused`, and `_eof_sent` start `False`,
  and are read only as conditions.
  They can't take a `# pragma: no mutate`.
  The other mutation of each line, `False` to `True`, is a real change
  that the pipe tests kill, and a pragma would hide both.
- **`without-asgi`:**
  `_dumps` calls `json.dumps(payload, allow_nan=False)`.
  The encoder reads `allow_nan` for truthiness, and rejects `nan` for `None` too.
- **`without-site`:**
  `unredirected` starts from a fragment of `""`, which survives as `None`,
  because it is returned as `target_fragment or fragment`
  and then read as `if not fragment`.
  A first build that fails holds `files={}`, which survives as `None`,
  because `content_id` reads it as `not previous.files` before iterating.
- **`without-markdown`:**
  `plain_text` walks an image's descendants with `node.walk(include_self=False)`.
  `None` is as falsy.
  `True` adds the image node itself,
  and `text_of` maps a node with no text of its own to `""`.
- **`without-durability-sqlite`:**
  `connect` passes `check_same_thread=False`, which survives as `None`.
  `True` makes the driver refuse a call from another thread,
  and both `False` and `None` allow it.

### Fast paths a slower arm already handles

`without-html` checks for exact types before it falls back to `isinstance`.
Its `render` and `fragments` each check four exact types
(`Element`, `Markup`, `str`, and `VoidElement`),
and an `isinstance` arm handles each of those types again:

```python
if type(item) is Element:  # mutant: type(None) is Element, never true
    ...
elif isinstance(item, Element):  # the same body, reached by subclasses
    ...
```

If a mutation closes a fast arm, the item reaches the `isinstance` arm,
which produces the same output.
For `Markup`, that arm calls `item.__html__()`, which returns the item itself.
The fast arms save the cost of an ABC check, and change no output.

Three more optimizations work the same way:

- **`children_of`'s identity checks.**
  `kind is str or kind is Markup` and `kind is Element or kind is VoidElement`
  are both repeated by `isinstance(children, SINGLE_CHILD_TYPES)` further down.
  Setting `kind` to `None` or `type(None)`,
  or turning either `or` into an `and`, leaves the result unchanged.
- **The shortcut for a single text child.**
  `elif len(children) == 1 and type(only := children[0]) is str:`
  closes an element in place, without pushing its closing tag onto the stack.
  With the target mutated to `type(None)`, the text goes through the stack,
  and the same two fragments come out in the same order.
  Changing `== 1` to `== 2` is _not_ equivalent,
  because it drops the second of two children.
  `test_text_followed_by_an_element_renders_both` kills it.
- **`attributes_of` skipping a redundant `str()`.**
  `value if type(value) is str else str(value)`
  becomes `str(value)` for everything.
  CPython's `str(x)` returns `x` itself for an exact `str`.

### SQL the database reads case-insensitively

SQL keywords, pragma names, and pragma values ignore case,
so a statement whose case mutmut changed is the same statement.
The `XX`-wrapped variants are syntax errors,
and any test that opens the store kills them.

This affects only statements written inside a function:

- `connect` in `without-durability-sqlite`:
  `PRAGMA journal_mode = WAL` and `PRAGMA synchronous = FULL`.
- `transacted` in `without-durability-sqlite`:
  `BEGIN IMMEDIATE`, `COMMIT`, and `ROLLBACK`.
- `migrate` in `without-durability-postgres`:
  `SELECT pg_advisory_xact_lock(%s)`.

If you check a journal mode yourself, use a database file.
An in-memory database reports `memory` whatever you asked for.

### `cast`'s type argument

`typing.cast(T, x)` returns `x` without looking at `T`,
so `cast(None, x)` is equivalent wherever a cast appears.
`without-durability`'s `run_durably`, `without-dag`'s `CompiledGraph.__call__`,
and `without-durability-redis`'s `read_entries` each have one or more.
Don't add a `# pragma: no mutate`.
It would also hide the mutation of the value on the same line,
which is a real change.

### Conjunctions an earlier guard makes redundant

`without-durability`'s `survives` compares two values' types
before it decides how to walk them:

```python
if type(one) is not type(other):
    return False
if isinstance(one, Mapping) and isinstance(other, Mapping):  # mutant: and -> or
```

After the type check, the two `isinstance` calls always agree,
so `or` accepts exactly what `and` accepts.
The pairs for `Mapping` and `AbstractSet` both survive this way.
Don't delete the second `isinstance`:
it narrows `other` for the type checker.

### Header names read through a case-insensitive lookup

HTTP field names ignore case ([RFC 9110](https://www.rfc-editor.org/rfc/rfc9110#section-5.1)),
so `headers.get_all` and `headers.first` lower-case both the name you ask for
and each key.
A literal passed to either survives a case swap.
This covers the `if-range`, `if-none-match`, `if-modified-since`,
and `range` lookups in `selection`.

A name being _written_ is not equivalent, because the bytes sent change.
A literal placed in a `ResponseStart`'s headers is sent exactly as written,
and a test that reads the response kills the mutant.

`without-site`'s `fragment_names` is the same case for HTML.
It reads `id` and `name` through `without_html.attribute`,
which ignores case as HTML does.

### Parses whose alternative cannot reach a different answer

Each of these mutants takes a different route to the same result.

In `without-asgi`'s `selection`, `_span_for` parses a `Range` header:

- **`partition(b"=")` as `rpartition`.**
  They differ only when the value holds a second `=`.
  `partition` leaves it in the range, so the digits don't parse.
  `rpartition` leaves it in the unit, so the unit isn't `bytes`.
  Both serve the whole representation.
- **`partition(b"-")` as `rpartition`.**
  A valid range holds one dash.
  A range with two, such as `--5`, leaves a position that isn't a number
  on one side or the other.
- **`if b"," in raw` as `b"XX,XX"`.**
  A range list such as `0-9,20-29` is no longer caught here.
  It reaches the digit parse, where `9,20-29` isn't a number,
  and the whole representation is served either way.

In the same module, `_range_allowed` checks
`condition.startswith((b'"', b"W/"))`, which survives as `b"w/"` and `XX`-wrapped.
A weak entity tag that isn't recognized reaches `parse_http_date`,
which rejects it, so the range isn't honored.
Recognizing the tag gives the same answer,
because `If-Range` requires a strong comparison.

`_entity_tags` has four:

- **`while index < len(joined)` as `<=`.**
  At the end of the input the slice is `b""`, and `b"" in b" \t,"` is true.
  The loop advances once more and exits with the same tags.
- **`index += 1` as `index += 2`, and `continue` as `break`,
  in the branch for `*`.**
  `b"*" in candidates` is checked before any tag is compared,
  so once a star is found, the rest of the scan can't change the answer.
- **`if closing < 0` as `<= 0` or `< 1`.**
  `find` starts at `index + 1`, so it returns -1 or at least 1.

`without-site`'s `HeaderRule.matches` splits its pattern with `partition("*")`,
which survives as `rpartition`.
`__post_init__` refuses a pattern with more than one `*`.

### Diagnostic prose

The wording of a log line or an error message can change
without changing what the message is for.
A test here pins what a message has to _name_, and leaves the wording editable.
Mutants of the wording survive,
because a `caplog` assertion looks for a substring
and `pytest.raises(match=...)` searches.

| Message | What the tests pin | What survives |
|---|---|---|
| `without-asgi`'s `assets._report` | the files it compressed, and the count of the rest | the wording |
| `AssetChanged`, `IsADirectoryError`, and the range-abort `OSError` | the `errno` and `filename` | the wording |
| `without-durability`'s worker log lines | the workflow, and the deadline, keys, error, or interval | `"is held by another pass"` |
| `without-durability`'s `Suspended` subclasses | the type, and `due` on `ScheduledWakeup` | the phrase each gives its base class |
| `without-site`'s development server | the number of files built, and the exception | the wording of a failure, and the elapsed time |

The worker's log matters most.
When a pass defers, blocks, or fails,
nothing in the queue records that afterwards.

The elapsed time survives (`perf_counter() - start` as `+ start`)
because the test doesn't control that clock.

Two mutants in `_report` are _not_ in this category, and tests kill them.
`rest > 0` decides whether a count is appended at all.
As `>= 0` it says "and 0 more", and as `> 1` it drops a count of one.

### Policy boundaries no fixture can sit exactly on

`without-asgi`'s `assets._encodings` drops a compressed copy
whose size is `>=` the original's.
The `>` mutant survives.
Killing it needs a file that compresses to exactly its original size,
and any new version of the codec would change that size.

A test covers the behavior next to it.
Its payload is small enough that gzip makes it larger and brotli makes it smaller.
That shows that a useless copy is dropped,
and that dropping one doesn't skip the codings after it.

### Timezone arguments behind an absolute conversion

In `without-asgi`'s `files`, `datetime.fromtimestamp(stat.st_mtime, UTC)`
survives with `None` for the timezone.
The value is only passed to `http_date`, which calls `.timestamp()`.
A naive local time and an aware UTC time give the same instant,
including in the hour that repeats when daylight saving ends.

The same mutation in `assets` is _not_ equivalent,
because `Asset.last_modified` is public, and a reader can see the difference.
`test_the_modification_time_is_carried_as_an_aware_utc_value` kills it.

### Unobservable defensive-path mutations

These are all in `without-http`:

- **Log text in an uncovered branch.**
  h2 rejects events for untracked streams before the handlers for them run,
  so those branches are marked `# pragma: no cover`.
- **The case of a header name on an HTTP/2 error response.**
  h2 lower-cases outbound header names, so the bytes sent are the same.
- **`writer.write(None)`.**
  It crashes the stream's task.
  The response is already in the shared h2 connection,
  which sends it after the next read, so the client still receives it.
- **State touched after a close.**
  `streams.pop(None, None)` leaves a finished stream in a dict
  whose entries only get a harmless `window.set()`.
  `events = []` as `None` crashes after the GOAWAY is written
  and the socket is closed.
  Whether that `TypeError` survives to teardown is a race.
- **The default in `next((v for n, v in headers if n == b":method"), b"")`.**
  h2 rejects a request with no `:method` before this runs.
- **`and` as `or` in `_run_request`.**
  The condition is
  `if not response_done and conn.our_state is h11.SEND_RESPONSE:`.
  The mutant differs only when the app has already sent its headers.
  It then calls `_send_simple`, which suppresses the error
  that h11 raises for a second response, and writes nothing.
  The other two mutants on that line are real changes, and the crash tests kill them.

### Guards asyncio's own flow control already decides

`without-http`'s in-memory `_PipeTransport` turns a paused reader
into a paused writer on the other end:

```python
def stall_writes(self) -> None:
    if not self._paused and self._protocol is not None:  # mutant: and -> or
        self._paused = True
        self._protocol.pause_writing()
```

The guard is needed, because asyncio asserts that writing isn't already paused.
The `or` mutant is still equivalent, because neither clause can be false:

- `link` sets `_protocol` before anything uses the transport.
- `StreamReader` pauses only when it isn't paused, and resumes only after a pause.
  `stall_writes` therefore never runs while paused,
  and `resume_writes` never runs while unpaused.

In `resume_writes`, `self._paused = False` survives as `None`.
As `True` it is a real change, where backpressure engages once and never again.
A test that pauses and resumes the pipe twice kills it.

### Arguments a library resolves to the same value

In each of these, leaving out the argument gives the same result.

`without-http`'s `pipe` passes the running loop to each constructor:

```python
reader = asyncio.StreamReader(limit=limit, loop=loop)  # mutants: loop=None, and the kwarg dropped
protocol = asyncio.StreamReaderProtocol(reader, loop=loop)  # same pair
writer = asyncio.StreamWriter(transport, protocol, reader, loop)  # mutant: reader -> None
```

Without it, the first two find the running loop themselves.
`StreamWriter` reads its `reader` only to raise a reader's exception from `drain()`,
and nothing on a pipe sets one.

`without-markdown`'s `split_attributes` converts an attribute value
that isn't a string or an integer:

```python
name: value if isinstance(value, str | int) else str(value)  # mutant: `or True`, value kept as-is
```

`without-html` converts it anyway when it builds the element.
Tests that set a `1.5` and a `True` kill the other two mutants on the line.

`without-site`'s compressors state their settings,
because the docstrings explain each choice.
Two of those settings match the library's default:
`quality=11` for brotli, and `mtime=0` for gzip.
Leaving either one out writes the same bytes.
The compression levels for gzip and zstd differ from the defaults,
and tests in `test_compress.py` kill their mutants.

### Names nothing reads back

`without-site`'s `write` names its temporary files, and nothing reads the names:

```python
with TemporaryDirectory(prefix="without-site-") as scratch:  # mutants: None, XX..XX, upper-case
    built = Path(scratch, "site")  # mutants: "XXsiteXX", "SITE"
...
return target.parent / f".{target.name}.{token_hex(8)}"  # mutants: token_hex(None), token_hex(9)
```

The prefix helps a person find a directory that a crash left in `TMPDIR`.
The random part has to be unique, which any length gives.
The tests pin what a user can observe:
the site is at the target, nothing is left beside it,
and the build happens elsewhere.

The development server names each build `<session>-<n>`,
where `session` is `token_hex(4)`.
A page that is open across a restart then sees a new id, and reloads.
Other lengths survive.
`session = None` repeats the last process's ids, and
`test_a_restarted_process_names_its_builds_apart_from_the_last_ones` kills it.

A first build that fails holds `NO_ASSETS`, and `assets=None` survives there.
A build with an error and no pages answers every request with the error
before anything reads its assets.

### Defaults only a test that leaves loopback can see

`without-site`'s `develop` and `preview` default to `host="127.0.0.1"`
and `port=8000`.
The tests run them on loopback, at an unused port.
To tell the default host from a dropped argument,
a test would have to listen on a public interface.
To test the default port, it would have to take the one
that a developer is likely to be using.

A test that passes a port and a layout, and fetches a page,
kills the `port=None` and dropped-`layout` mutants.

### Escapes that spell the same string

mutmut upper-cases a string literal.
If all of its letters are inside escapes, the string doesn't change:
`"\u21a9\ufe0e"` and `"\u21A9\uFE0E"` are both the backlink arrow
on `without-markdown`'s footnotes.

### Killing test excluded by the trampoline

mutmut replaces every function with a **trampoline**,
which calls either the original or a mutant.
The trampoline doesn't run an async generator's `finally`
when `aclose()` triggers it.
A test that asserts that teardown passes in the real suite
and fails before mutmut has mutated anything.
Such a test is marked `@pytest.mark.no_mutation`, and mutmut skips it.

A mutant that only a skipped test would kill then survives.
In `without-http`'s `_with_release`, `if not fully_read:` as `if fully_read:`
is a real change that the skipped test catches in the ordinary suite.

## Writing tests that kill mutants

- **Assert concrete output.**
  An assertion on the exact value, bytes, or message
  kills every mutation of a field, keyword, or literal at once.
  `assert head.status == 500` kills the mutant of the `:status` value.
  An assertion on a whole frame kills the mutants of every key in it.
- **Anchor an error message whose exact text matters.**
  `pytest.raises(match="at least one sink")` also matches the `XX`-wrapped message.
  `match=r"^tee requires at least one sink$"` doesn't.
- **Test the exact limit.**
  `>= max_age` and `> max_age` differ only when the two are equal,
  so set the injected clock to exactly `opened + max_age`.
  `limit < 1` and `limit <= 1` differ only at `limit == 1`.
- **Use distinct values that aren't defaults.**
  A broken function can return `0`, `""`, or the first enum member by accident.
  Give each field a different value, so swapped arguments show up.
- **Empty a cache that lasts for the whole process.**
  mutmut runs every mutant in one process.
  A process-wide cache, such as `without-html`'s `tag_markup`,
  is full before the first mutant runs.
  Its body never runs again, so every mutation of the body survives.
  - Clear the cache in an autouse fixture,
    as `packages/without_html/tests/conftest.py` does.
  - In the test, assert that the cache is empty first
    (`cache_info().currsize == 0`).
  - Assert the value, which kills mutations of the body.
  - Assert that a second call returns the same object,
    which kills a mutant that rebuilds the value each time.

## Considered and rejected: the type-checker filter

mutmut has a
[type-checker filter](https://mutmut.readthedocs.io/en/latest/#filter-generated-mutants-with-type-checker)
(`type_check_command`).
It runs mypy over the mutated source,
and counts any mutant with a type error as caught.
We don't use it, for two reasons.

**It removes almost none of our pragmas.**
Each `# pragma: no mutate` here guards a mutation that type-checks
and changes no behavior, such as a value that equals a field's default,
or `zip(strict=True)` where the lengths always match.
The filter catches mutations that _don't_ type-check.
It would remove a few survivors described above,
such as `multi_segment=None` and `writer.write(None)`.

**It can't run on `without-streams`.**
mutmut's rewrite of the `@overload` functions in `wiring.py`
makes mypy report that an overloaded function needs an implementation.
The filter can't map that line back to a mutant,
so it raises an error and stops the run.
Every package shares one `mutate` recipe, so we can't turn it on for all of them.
