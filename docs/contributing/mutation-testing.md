# Mutation Testing

Mutation testing measures whether the test suite actually *constrains* behavior:
[`mutmut`](https://mutmut.readthedocs.io/) systematically edits the source (an `if a` becomes
`if not a`, a `+` becomes `-`, a literal `1` becomes `2`) and re-runs the tests. A mutant that
tests still pass against is a *survivor*: a change to production behavior that nothing detects.
A survivor is either a hole in the tests or an *equivalent mutant* (an edit that cannot change
any observable behavior, so no test could ever catch it).

The goal is to drive each package to **zero non-equivalent survivors**: close every real hole
with a test, and be left only with equivalent mutants that no test could kill. This file is the
source of truth for which survivors are equivalent and *why*, so a run that finds them does not
mistake them for test holes.

Run it per package (it must run inside the package for the `src/` layout to resolve):

```console
$ just mutate without-dag            # run every mutant
$ just mutate without-dag results    # list survivors from the last run
$ just mutate without-dag browse     # interactive TUI
```

`just mutate-all` sweeps every package with the same interface (`just mutate-all` to run,
`just mutate-all results` to list survivors), printing each package under its own header and
a final ok/FAILED summary table.

The `mutate` recipe writes the per-run mutmut `setup.cfg`; its comments explain each setting
(why `-n0`, the `no_mutation` marker filter, the `assert_never` skip pattern).

A re-run after *adding tests* has to start from a cold cache. mutmut keeps each mutant's
result in `mutants/<source path>.meta`, keyed on the source it was generated from, and skips
any mutant whose source has not changed since. Tests are not part of that key, so a run that
follows nothing but new tests replays the previous verdicts in a few seconds and reports the
same survivors however good the tests are. `rm -rf packages/<pkg>/mutants` before the
confirming run, having extracted the diffs first, since `mutmut show` reads the same
directory.

A package whose source is pure pass-through generates no mutants at all (`without-env`, whose
`EnvContext` has no operators, literals, or branches to mutate). mutmut hardcodes `exit(1)` in
that case with no config knob to allow it, so the `mutate` recipe absorbs it: a run that mutates
zero files reports success rather than `FAILED`. A run that *does* build mutants but leaves them
uncovered still fails, since that is a genuine test hole.

## Equivalent-mutant categories

When a survivor is not a test hole, it falls into one of the categories below. Each is genuinely
unkillable (or unreachable by mutmut's own suppression), with a concrete example.

### Match-case drops

The category mutmut structurally cannot suppress. mutmut's `operator_match` mutates a `match` by
*dropping one `case` at a time*, applied to the whole `Match` node. Its pragma/pattern suppression
only fires on `BaseExpression` nodes, so **no `# pragma: no mutate` can suppress a dropped case**,
and neither can the `do_not_mutate_patterns` regex (also gated to expressions).

Dropping an *exhaustiveness* default is equivalent because the default is unreachable for valid
input. Every closed `match` ends this way:

```python
match event:
    case HttpResponseStart(...): ...
    case HttpResponseBody(...): ...
    case _ as unreachable:
        assert_never(unreachable)   # dropping this case: valid input still matches a real arm above
```

`assert_never` only runs if a value outside the type reaches it, which the type system forbids.
Dropping the arm changes behavior only for input that "cannot happen", so it is equivalent. (The
`assert_never` *expression* mutation — `assert_never(unreachable)` → `assert_never(None)` — is
suppressed by the recipe's skip pattern; only the whole-case *drop* survives.)

`without-durability`'s worker contributes one of these: `passes`'s `advance` matches an
`Outcome` over its three arms and closes with `assert_never`, and the dropped case leaves
every valid outcome matching an arm above it.

Dropping a *redundant* case is likewise equivalent when the fallthrough does the same thing: a
trailing case whose body is a no-op (a bare `continue` at the bottom of a loop) behaves identically
whether present or dropped. Prefer deleting such a case outright, so it falls through to a documented
comment and mutmut has nothing to drop, rather than leaving it as a survivor to explain here.

### Loop control the loop condition already decides

`continue` and `break` are interchangeable where the loop's own condition is already
false, which mutmut swaps freely. `without-dag`'s scheduler ends this way, in `drive`:

```python
while sorter.is_active():
    while ready and (limit is None or len(running) < limit):
        ...spawn each ready node...
    if not running:
        continue                    # mutant: continue -> break
    done = await completed.get()
```

Reaching that guard means the fill loop drained `ready` (it exits on a full `limit`
otherwise, and then `running` is non-empty), and every node the sorter had passed out
has been marked done, so `is_active()` is false and `continue` leaves the loop
immediately. `break` leaves it too. The guard exists for the run where a checkpoint
supplies a graph's last nodes: without it, nothing is in flight and `completed.get()`
waits forever.

Note the sibling mutation one loop up, `continue -> break` on the branch that skips an
already-supplied key, is *not* equivalent: it stops filling early, so a supplied node
delays its ready siblings by a whole completion round. That one is killed by
`test_drive_keeps_filling_past_a_node_whose_result_is_supplied`, which pins the
property that resuming from a checkpoint does not serialize the work that is left.

### `suppress()` of a subclass alongside its base

`without-http`'s HTTP/2 path guards several defensive operations with:

```python
with suppress(h2.exceptions.ProtocolError, h2.exceptions.StreamClosedError):
    ...
```

`StreamClosedError` **is a subclass of** `ProtocolError`, so `suppress(ProtocolError)` already
catches it. Mutations that drop `StreamClosedError` or replace either argument with `None` are
equivalent: the set of caught exceptions is unchanged. The variant that drops the *base* differs
only if a non-`StreamClosed` `ProtocolError` is raised inside — but these blocks wrap a stream
reset / bad-request send / data ack that only raises on an already-doomed stream, not
deterministically reachable from a test.

### Boolean / sentinel / sort-key equivalents

A value read only in a boolean context is equivalent under `True`/`False`/`None` swaps that
preserve truthiness:

```python
# without-web/router.py — multi_segment is only read as `not multi_segment`, so None == False
def _render_value(..., *, multi_segment: bool) -> str:
    if not multi_segment and "/" in rendered:   # mutant: multi_segment=False -> None, both falsy
        ...
```

A sort key is equivalent under any change that preserves the *ordering*, not the value:

```python
# without-web/trie.py — used only as `sorted(..., key=_param_precedence)`
def _param_precedence(item) -> int:
    return 1 if converter.name == "str" else 0  # mutant: 1 -> 2. Values are {0, str}; 0 < 2 orders
    # identically to 0 < 1, so the sort result is unchanged
```

Others in this class: `authority = b"" -> None` when `authority` is only read as `if authority`;
`request_done = True -> None` / `more_body=False -> None` where the flag feeds only an `if`;
`_dumps`'s `json.dumps(payload, allow_nan=False) -> allow_nan=None` in `without-asgi`, since the
stdlib encoder reads `allow_nan` for truthiness and `None` rejects `nan` exactly as `False` does
(verified empirically); and `_with_release`'s `fully_read = False -> None` in `without-http`, whose
value reaches only `if not fully_read` and a boolean conjunction.

`without-site` has two. `unredirected` asks where a redirect leads with an arriving fragment
of `""`, which survives as `None`: the fragment is only returned as `target_fragment or
fragment` and then read as `if not fragment`. And a first build that fails holds `files={}`,
which survives as `None`, since `content_id` reads the previous build's files only as `not
previous.files` before anything iterates them.

`without-markdown`'s `plain_text` walks an image's descendants with
`node.walk(include_self=False)`. `None` is as falsy, and `True` adds the image node itself, which
`text_of` maps to `""` like every node with no text of its own.

`without-durability-sqlite`'s `connect` contributes one more: `check_same_thread=False` survives
as `None`, since the flag reaches the driver as a truthiness. Verified against its own control,
which is what makes the probe worth anything here: `True` refuses a call made from a thread other
than the one that opened the connection, and `False` and `None` both admit it, which is what this
store needs because every call hops to a pool thread.

`without-http`'s in-memory `_PipeTransport` contributes three more of the same shape:
`_closing`, `_paused`, and `_eof_sent` each start `False` and are read only as conditions
(`if self._closing`, `if not self._paused`, `if self._eof_sent or ...`), so `None` behaves
identically. They cannot take a `# pragma: no mutate`, because the *other* mutation of each line
(`False -> True`) is a real behavior change that the pipe tests do kill, and a pragma would blind
both.

### Fast paths a slower arm already handles

`without-html` dispatches on exact type before falling back to `isinstance`, so the same
input has two routes through the same code and a mutation that closes the fast one is
invisible. `render` and `fragments` each check four exact types ahead of an `isinstance`
ladder that handles every one of them again:

```python
if type(item) is Element:  # mutant: type(None) is Element, never true
    ...
elif isinstance(item, Element):  # the same body, reached by subclasses
    ...
```

Disabling any of the four exact-type arms (`Element`, `Markup`, `str`, `VoidElement`, in
both walks) sends the item to the `isinstance` arm below, whose body is either a literal
duplicate or a superset that resolves to the same thing: `type(item) is Markup` appends the
item verbatim, and `isinstance(item, str)` reaches
`item.__html__() if isinstance(item, SupportsHtml) else escape_text(item)`, which for a
`Markup` appends the item verbatim, since its `__html__` returns itself. The fast arms buy
a pointer comparison over an ABC check, not different
output, which is why no test can see one go.

`children_of`'s identity ladder has the same shape: `kind is str or kind is Markup` and
`kind is Element or kind is VoidElement` are both shadowed by the
`isinstance(children, SINGLE_CHILD_TYPES)` check behind them, so `kind = None`,
`kind = type(None)`, and either `or` turned into an `and` all leave the return value
unchanged.

Two more optimizations fall in the same class:

- **The lone-text-child shortcut.**
  `elif len(children) == 1 and type(only := children[0]) is str:` closes an element in place
  rather than pushing its closing tag onto the stack. Mutating the walrus target to
  `type(None)` sends a single text child back through the stack, where the `str` arm escapes
  it and the pushed closing tag follows: the same two fragments in the same order. The
  `== 1` to `== 2` sibling is *not* equivalent, since it drops the second child of a
  two-child element, and `test_text_followed_by_an_element_renders_both` kills it.
- **`attributes_of` skipping a redundant `str()`.** Under the `type(None)` mutant,
  `value if type(value) is str else str(value)` becomes `str(value)` for everything.
  CPython's `str(x)` returns `x` itself for an exact `str` (verified empirically), and every
  other value reaching that line already took the `str(value)` arm, so the stored value is
  identical.

### Codec-name case swaps

The wire codecs are named once per module (`_ASCII = "ascii"`, `_LATIN1 = "latin-1"`) rather than
repeated at each `.encode`/`.decode` call. mutmut's `operator_string` mutates that one literal three
ways: the `"XXasciiXX"` wrap is an invalid codec (`LookupError`) and the `.decode(None)` at each call
site is a `TypeError`, both killed by any test that exercises the path. Only the *case swap*
(`"ascii"` → `"ASCII"`) survives, because codec lookup is case-insensitive so the emitted bytes are
identical. That leaves one survivor per constant, in `h11_wire`, `h2_wire`, `ws_wire`, `server`, and
`client` (`without-http`) and `files`, `selection`, and `assets` (`without-asgi`), and two in
`without-site`'s `compress`, which encodes a coding's name and a media type to ASCII once each
rather than on any wire. Hoisting the name
is what keeps this to one documented survivor per module instead of a `# pragma: no mutate` on every
call site (which would also blind the killable `LookupError`/`TypeError` mutants).

### SQL the database reads case-insensitively

The same swap one layer along, and the reason is the same: SQL keywords, pragma names, and the
values a pragma takes are all case-insensitive, so a statement mutmut re-cases is the statement
the database was already going to run. The `XX`-wrapped variants are not equivalent and are
killed by any test that opens the store, since a wrapped statement is a syntax error.

That leaves one survivor per literal, in `without-durability-sqlite`'s `connect`
(`PRAGMA journal_mode = WAL` and `PRAGMA synchronous = FULL`, each surviving both a
lower-cased whole and an upper-cased pragma name) and its `transacted`
(`BEGIN IMMEDIATE`, `COMMIT`, `ROLLBACK`), and in `without-durability-postgres`'s `migrate`
(`SELECT pg_advisory_xact_lock(%s)`). Verified against a file-backed database rather than
`:memory:`, where every journal mode reads back as `memory` and the check proves nothing:
`pragma journal_mode = wal` leaves the file in WAL exactly as the upper-cased form does.

These are the statements that happen to be written at the point of use, and that is the whole
list because of a limit worth stating plainly: mutmut mutates function bodies, so a
module-level constant is copied into the mutant tree verbatim and never mutated. Every other
statement in the two SQL stores lives in one, and so does every Lua script in
`without-durability-redis`, which is where those stores keep their exclusion. A mutation score
for a store says nothing about the SQL or the Lua it runs; what covers those is the
cross-store conformance suite in `packages/integration`, which drives each store against a
real server.

### `cast`'s type argument

`typing.cast(T, x)` returns `x` without looking at `T`, so the `cast(None, x)` mutant is
equivalent wherever a cast appears: `without-durability`'s `run_durably`
(`cast(Out, checkpoint[run.output])`) and both arms of `without-durability-redis`'s
`read_entries`. A `# pragma: no mutate` is the wrong answer here, because it would also blind
the *other* mutation of the same line, which is the value expression and a real change.

### Conjunctions an earlier guard makes redundant

`without-durability`'s `survives` compares two values' types before it decides how to walk
them, which makes each `isinstance` pair a conjunction whose operands cannot disagree:

```python
if type(one) is not type(other):
    return False
if isinstance(one, Mapping) and isinstance(other, Mapping):  # mutant: and -> or
```

Past the type check the two operands are the same question asked twice, so `or` admits exactly
what `and` admits. Both pairs (`Mapping` and `AbstractSet`) survive that way. The second
`isinstance` is not redundant to *delete*, since it is what narrows `other` for the type
checker, so this is a survivor to explain rather than a line to simplify.

It is the same shape as the flow-control guard below, where neither clause can be false while
the other is true, reached by a check above rather than by a library's own invariants.

### Header names read through a case-insensitive lookup

`headers.get_all` and `headers.first` lower-case both the wanted name and each key, because
HTTP field names are case-insensitive (RFC 9110). A literal passed to either is therefore
equivalent under mutmut's case swap: `headers.first(raw, b"if-range")` and
`b"IF-RANGE"` read the same field. This covers the `if-range`, `if-none-match`,
`if-modified-since`, `range`, and `accept-encoding` lookups in `selection` and `assets`.

A name being *written* is a different matter and is not equivalent, since the emitted bytes
change: `add` and `replace` lower-case on introduce, but a literal placed directly into a
`ResponseStart`'s header tuple is emitted verbatim, so every such constant is killed by a
test that reads the response.

`without-site`'s `fragment_names` has the same shape for HTML: it reads `id` and `name` through
`without_html.attribute`, which matches attribute names case-insensitively as HTML does, so
`"ID"` and `"NAME"` read the same attributes.

### Parses whose alternative cannot reach a different answer

`selection._span_for` splits the `Range` unit with `partition(b"=")`, and the
`rpartition` mutant survives. The two differ only when the value holds a second `=`, and in
that case neither can produce a span: `partition` leaves the `=` inside the range spec, so
the digit parse fails, while `rpartition` puts it inside the unit, so the unit is no longer
`bytes`. Both answer with the whole representation.

`selection._entity_tags`'s `while index < len(joined)` survives as `<=`. At `index ==
len(joined)` the slice is `b""`, and `b"" in b" \t,"` is true, so the extra iteration
advances the index once and the loop exits with the same tag list.

Two more in the same module survive because a *failure* downstream produces the answer the
check was there to produce:

- `_span_for`'s `if b"," in raw` guard against multi-range requests survives the
  `b"XX,XX"` wrap. The wrapped literal turns a single-character membership test into a
  substring one that never matches, so a multi-range spec is no longer recognised as
  such - but it then reaches the digit parse, where `9,20-29` is not a number, and the
  whole representation is served either way.
- `_range_allowed`'s `condition.startswith((b'"', b"W/"))` survives both `b"w/"` and the
  `XX` wrap. Failing to recognise a weak entity-tag routes the value into
  `parse_http_date`, which rejects it, which returns "do not honor this range" - exactly
  what recognising it as weak would have concluded, since `If-Range` requires a strong
  comparison.

Both are worth stating rather than leaving as puzzles, because each *looks* like a hole and
the reasoning that clears it is not local to the mutated line.

`_span_for`'s second split, `raw.strip().partition(b"-")`, survives as `rpartition` for a
similar reason. The two agree on every well-formed spec, since `0-9` and `-100` hold one
dash; a spec with two (`--5`) leaves a non-numeric position on one side either way.

Three more in `_entity_tags` survive because `*` short-circuits everything downstream. The
`*` branch's `index += 1` mutates to `index += 2`, and its `continue` to `break`; neither
can change an answer, because `b"*" in candidates` is checked before any tag is compared,
so a list that contains a star is "not modified" whatever else the scan collected. And
`if closing < 0` survives as `<= 0` and `< 1`, since `find` is called from `index + 1` and
so returns either `-1` or an index of at least one: a `closing` of exactly zero is not
reachable.

`without-site`'s `HeaderRule.matches` splits its pattern at the splat with `partition("*")`,
and `rpartition` survives: `__post_init__` refuses a pattern with more than one `*`, so the
two split the same string at the same place.

### Diagnostic prose

`assets._report`'s warning and the messages inside `AssetChanged`, `IsADirectoryError`, and
the range-abort `OSError` carry `operator_string` mutants that survive: an `XX`-wrapped or
case-swapped sentence still reaches a `caplog` substring assertion, and `pytest.raises(...,
match=...)` is a `re.search`, so `"XXnot a regular fileXX"` still matches
`"not a regular file"`. What these messages must *do* is asserted instead, and that is what
the tests pin: the report names the files it compressed and counts the ones it did not, and
each error carries the `errno` and the `filename` a reader needs to act on. Pinning the
prose itself would freeze wording that should stay editable.

The two boundary mutants in the same function are *not* in this class and are killed:
`rest > 0` decides whether a count is appended at all, so `>= 0` says "and 0 more" and
`> 1` drops a real count of one.

`without-durability`'s worker is where the split between prose and content is sharpest,
because its log is the only trace some paths leave: a pass that defers, blocks, or fails
writes nothing to the queue that says so afterwards. So each line is pinned on what it must
*name* rather than on how it reads, and those assertions kill every `logger.info(None)`
mutant: the workflow on all four lines, the deadline on the sleeping one, the keys on the
blocked one, the error on the failure, and the interval on the deferral. What is left is the
one literal that carries no such value, `"is held by another pass"`, which survives all three
of its mutations because the line still names the workflow and the interval either way.

The `waiting` phrase each `Suspended` subclass hands its base is the same class of survivor:
`"to be told"`, `"to be sent something"`, and `f"until {due.isoformat()}"` reach only the
message. What a subclass must do is carry the kind of wait as a *type*, which every driver
matches on and the tests assert, and for `ScheduledWakeup` to carry the deadline as `due`,
which the worker schedules from.

`without-site`'s development server logs to the terminal its author is watching, and is pinned
the same way: each build's line names how many files it built, which kills `logger.info(None)`,
and a failed build's line carries the exception, which is what the author reads. What survives
is the wording of the failure line and of `restart_process`'s, and the elapsed time on the
build line (`perf_counter() - start` → `+ start`), which no test can observe without a clock it
controls.

### Policy boundaries no fixture can sit exactly on

`assets._encodings` drops a coding whose output is `>= ` the identity size, and the `>`
mutant survives, since killing it needs an encoding that lands byte-for-byte on the
original length. That is a measure-zero case: any codec version bump moves it, so a fixture
pinned to it would be a standing flake rather than a test. The neighbouring behaviour is
covered instead, by a payload small enough that gzip's container grows it while brotli
still shrinks it, which pins both that a useless coding is dropped and that dropping it
does not skip the codings after it.

### Timezone arguments behind an absolute conversion

`datetime.fromtimestamp(stat.st_mtime, UTC) -> (..., None)` survives in `files`, because the
value reaches the wire only through `http_date`, which calls `.timestamp()`; that is an
absolute instant, so a naive local datetime formats to the same GMT string. Verified across
a DST fall-back hour, where the local time is ambiguous, and the round trip still holds.

The same mutation in `assets` is *not* equivalent, because `Asset.last_modified` is a public
field where naive-versus-aware is observable, and
`test_the_modification_time_is_carried_as_an_aware_utc_value` pins it.

### Unobservable defensive-path mutations

Defensive code can carry mutations that produce no observable difference. From `without-http`'s
HTTP/2 server:

- **Log-message text.** `logger.warning(f"...") -> logger.warning(None)` inside a
  `# pragma: no cover` branch (untracked-stream handlers h2 rejects before they run). The log line
  changes; no behavior does, and there is no caplog assertion convention.
- **Header case.** `(b":status", ...) -> (b":STATUS", ...)` on an error response. h2's
  `normalize_outbound_headers` lowercases header names on the wire, so the emitted bytes are
  identical (verified empirically).
- **`writer.write(None)`.** Crashes the per-stream task, but the buffered response already sits in
  the shared `h2.Connection` and is re-flushed on the next `receive_data`, so the client still
  gets it (verified empirically).
- **Post-close / racing internal state.** `streams.pop(None, None)` leaks a finished stream into a
  dict that only gets a harmless `window.set()`; `events = [] -> None` crashes *after* the GOAWAY
  is written and the socket closed. Neither changes what the client observes, and whether the
  internal `TypeError` survives to teardown or is pre-empted by `CancelledError` is a race with no
  timing-free kill.
- **Unreachable defaults.** `next((v for n, v in headers if n == b":method"), b"")` — the default
  is unreachable because h2 rejects a request with no `:method` before this code runs.
- **`and` → `or` on the crash-to-500 guard.** `without-http`'s `_run_request` ends with
  `if not response_done and conn.our_state is h11.SEND_RESPONSE:`. The `or` mutant differs only when
  the app already sent response headers (state `SEND_BODY`, so the `is` clause is false): it then
  calls `_send_simple`, whose `suppress(h11.ProtocolError, OSError)` swallows the illegal
  second-response send, writing nothing. `_send_simple` can only emit when the state *is*
  `SEND_RESPONSE`, exactly when `and` also fires, so `or` never produces an observable 500 that `and`
  would not. (The `is` → `is not` and `not response_done` → `response_done` mutants on the same line
  are real behavior changes, killed by the crash tests.)

### Guards asyncio's own flow control already decides

`without-http`'s in-memory `_PipeTransport` translates a paused reader into a paused peer writer,
and both halves are guarded the same way:

```python
def stall_writes(self) -> None:
    if not self._paused and self._protocol is not None:  # mutant: and -> or
        self._paused = True
        self._protocol.pause_writing()
```

The guard is load-bearing (asyncio's `FlowControlMixin.pause_writing` asserts `not self._paused`,
and `resume_writing` asserts `self._paused`), but the `or` mutant is still equivalent, because
neither clause can be false when the other is. `_protocol` is set by `link` before any use, and
`StreamReader` only calls `pause_reading` when it is not already paused and `resume_reading` only
after a pause, so `stall_writes` never runs while paused and `resume_writes` never runs while
unpaused. `resume_writes`'s `self._paused = False -> None` is likewise truthiness-only; its
`False -> True` sibling *is* a real change (backpressure that engages once and never again) and is
killed by driving the pipe through two pause/resume rounds.

### Arguments a library resolves to the same value

`pipe` builds each endpoint from the running loop, which every constructor it passes it to would
have found on its own:

```python
reader = asyncio.StreamReader(limit=limit, loop=loop)  # mutants: loop=None, and the kwarg dropped
protocol = asyncio.StreamReaderProtocol(reader, loop=loop)  # same pair
writer = asyncio.StreamWriter(transport, protocol, reader, loop)  # mutant: reader -> None
```

`StreamReader` and `StreamReaderProtocol` fall back to `get_event_loop()`, which inside a running
coroutine is the same object that was passed, so all four loop mutants are equivalent. The
`reader -> None` mutant is equivalent for a different reason: `StreamWriter` reads `_reader` only to
re-raise a reader exception from `drain()`, and nothing on a pipe ever sets one.

`without-markdown`'s `split_attributes` stringifies an attribute value that `without-html` does not
take (markdown-it allows a `float`), and `without-html` stringifies anything that is not a string
or a boolean when it builds an element, so the `or True` mutant that passes the `float` through
writes the same bytes:

```python
name: value if isinstance(value, str | int) else str(value)  # mutant: `or True`, value kept as-is
```

The other two mutants on the line are killed by a `1.5` and a `True` set by a test plugin.

`without-site`'s compressors pass the level each was chosen at, and for two of them that is the
library's own default: `brotli.compress` defaults to quality 11, and on Python 3.14
`gzip.compress` defaults to `compresslevel=9` and `mtime=0`. Dropping either argument writes the
same bytes. They stay explicit because the levels are the decision the docstrings explain. zstd's
level is not in this class: its default is 3, which
`test_a_zstd_copy_is_compressed_harder_than_zstds_default` catches, and level 20 asks for a window
over the 8 MB beyond which RFC 9659 lets a browser refuse a frame, which
`test_a_zstd_copy_decodes_within_the_window_a_browser_allows` catches by decoding with that cap.

### Names nothing reads back

`without-site`'s `write` names its scratch space and its renames, and nothing reads the names:

```python
with TemporaryDirectory(prefix="without-site-") as scratch:  # mutants: None, XX..XX, upper-case
    built = Path(scratch, "site")  # mutants: "XXsiteXX", "SITE"
...
return target.parent / f".{target.name}.{token_hex(8)}"  # mutants: token_hex(None), token_hex(9)
```

The prefix only helps a person find a directory a crash left in `TMPDIR`, the name inside it is
moved away before anyone sees it, and `beside` needs a name no other file has, which any length
of random hex gives. The tests pin what is observable instead: the site lands at the target,
nothing is left beside it, and the build happens away from the target's parent.

Its development server names each build `<session>-<n>`, where the session is `token_hex(4)`
drawn once per process, so a page open across a restart sees a new id and reloads. `token_hex(5)`
and `token_hex(None)` (32 bytes) are as unique, so they survive; `session = None` repeats the
last process's ids and is killed by `test_a_restarted_process_names_its_builds_apart_from_the_last_ones`.
A first build that fails holds `NO_ASSETS` in place of an inventory, and `assets=None` survives
there, because a build with an error and no pages answers every request with the error before
anything reads its assets.

### Defaults only a test that leaves loopback can see

`without-site`'s `develop` and `preview` default to `host="127.0.0.1"` and `port=8000`, and
pass `host` through to the server. Its tests run it on loopback, at an unused port they pick, so they cannot
tell the default host from a dropped argument without listening on a public interface, nor test
the default port without taking the one a developer is likeliest to be using. The `port=None`
and dropped-`layout` mutants are killed by a test that passes both and fetches a page at the
URL the layout serves it at, for each of the two.

### Escapes that spell the same string

mutmut's case swap upper-cases a string literal, and in one whose letters are all inside escapes
the result is the same string: `"\u21a9\ufe0e"` and `"\u21A9\uFE0E"` are both U+21A9 U+FE0E, the
backlink arrow on `without-markdown`'s footnotes.

### Killing test excluded by the trampoline

mutmut rewrites every function into a trampoline that dispatches to the original or a mutant. That
trampoline **does not run an async generator's `aclose()`-triggered `finally`**. A test that
asserts exactly that teardown fails the mutmut baseline while passing the real suite, so it is
marked `@pytest.mark.no_mutation` and excluded. A mutant whose *only* killing test is excluded then
survives — e.g. in `without-http`'s `_with_release`, `if not fully_read:` → `if fully_read:` is a
real behavior change the excluded test would otherwise catch.

A test run in a subprocess is excluded the same way, because the subprocess imports the unmutated
source rather than mutmut's copy. `without-site`'s `restart_process` replaces the process with
`os.execv`, so `test_a_restart_runs_the_same_command_again` runs it in one, and mutmut reports
its mutants as having no tests.

## Writing tests that kill mutants

Patterns that generalize (the `mutation-testing` skill has the full method):

- **Assert concrete output, not that it "works".** A test that asserts an exact parsed value, the
  exact response bytes, or the exact raised message kills every field/keyword/literal mutation in
  one shot. `assert head.status == 500` kills the `:status` value mutant; asserting a whole frame
  dict kills every key mutation in it.
- **Anchor error-message matches.** `pytest.raises(match="at least one sink")` still matches the
  `XX`-wrapped string mutation of that message. Use `match=r"^tee requires at least one sink$"` so
  the exact text is load-bearing.
- **Hit the exact boundary.** `>= max_age` → `> max_age` only diverges at *equality*: drive the
  injected clock to exactly `opened + max_age`. `limit < 1` → `<= 1` only diverges at `limit == 1`.
  These are deterministic, never timing-based.
- **Use distinct non-default values.** A field set to `0`, `""`, or the first enum member can make
  a broken function pass by coincidence; give each field a different, non-default value so an
  argument swap surfaces.
- **Empty a process-global memo before the test that pins it.** A whole run happens in one process,
  so a process-wide memo (`without-html`'s `tag_markup` and `CHECKED_ATTRIBUTE_NAMES`) is already
  warm from the stats pass before the first mutant runs, and the body behind it never executes
  again. Every mutation of that body then survives however wrong it is, because every call reads
  the warm entry back instead. This is the one place in a suite where "the process is reused" is
  load-bearing, so the memos are emptied by an autouse fixture in
  `packages/without_html/tests/conftest.py` rather than by whichever test happens to need it. A
  test that depends on a cold memo then asserts that it *is* cold (`cache_info().currsize == 0`,
  the name not yet admitted), so the dependency is visible and the fixture cannot quietly stop
  mattering. Then assert the built value *and* that a second call returns the same object: the
  first half kills mutations of the body, the second kills a mutant that rebuilds instead of
  reading back, whose returned value is correct either way.

## Considered and rejected: the type-checker filter

mutmut's [type-checker filter](https://mutmut.readthedocs.io/en/latest/#filter-generated-mutants-with-type-checker)
(`type_check_command`) runs mypy over the whole mutated tree once and marks any mutant that
produces a type error as caught, without running it against the suite. It is deliberately **not
enabled** here, for two reasons.

It removes none of the suppression machinery. Every `# pragma: no mutate` in this codebase guards
a mutation that is *type-valid but behavior-equivalent*: truthiness (`bool(msg.get(k, False))` →
`None`), a value that equals a field default, `zip(strict=True)` where
lengths are always equal. mypy sees no error in
any of these, so the pragmas stay. The filter only catches *type-invalid* mutations (assigning
`None` into a non-optional slot, `cast(T, x)` → `cast(None, x)`), a set almost disjoint from what
the pragmas suppress. It would auto-catch a few hand-documented equivalent survivors (the
`multi_segment=False` → `None` on a `bool` parameter, `writer.write(None)`), but that is a small,
package-specific win, not a reduction in pragmas.

It cannot run on `without-streams` at all. mutmut's trampoline rewrite of the `@overload` functions in
`wiring.py` makes mypy report "an overloaded function outside a stub file must have an
implementation" on a line the filter cannot map back to any mutant, so
`filter_mutants_with_type_checker` raises and aborts the whole package run. This fires even with
every pragma intact, so the filter can't be turned on uniformly through the shared `mutate` recipe.
