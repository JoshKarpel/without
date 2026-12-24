# without-cli

Command-line parsing as values.

- **A token is one declaration with three uses.**
  It parses an argument, it is that argument's help entry,
  and it gives the handler a typed value.
- **A command is a value you can pass around.**
  Declaring one registers nothing.
- **Parsing is a pure function from argv to an outcome.**
  It never prints or exits the process.

The [`without_cli` API reference](reference.md) lists everything it exports.

```python
verbose = count(("-v", "--verbose"), summary="Raise log level; repeat for more.")
endpoint = option(
    "--endpoint",
    default("http://localhost:8000", STR),
    sources=(FromEnv("TODOS_ENDPOINT"),),
)


@dataclass(frozen=True, slots=True)
class Session(Streams):
    client: Client
    verbosity: int


@command("add", argument("text", once(STR)), option(("-t", "--tag"), many(STR)), summary="Add a todo.")
async def add(session: Session, text: str, tags: tuple[str, ...]) -> int:
    todo = await session.client.create(text, tags)
    session.stdout.write(f"{todo.id}\n")
    return 0


@asynccontextmanager
async def session(streams: Streams, level: int, base: str) -> AsyncIterator[Session]:
    async with Client.connect(base) as client:
        yield Session(
            stdin=streams.stdin,
            stdout=streams.stdout,
            stderr=streams.stderr,
            client=client,
            verbosity=level,
        )


app = group("todos", verbose, endpoint, state=session, commands=(add, ...))

if __name__ == "__main__":
    raise SystemExit(run(app))
```

## The bet: a parser is a value, not a decorator's side effect

`without-cli` exists because of what the established parsers entangle.
[Alternatives](alternatives.md) has the evidence:
one program written four ways against `argparse`, `click`, and `typer`,
with what each parameter costs and what a type checker catches.

`click` already has values in the right places.
Its parameters are objects you can construct and share,
`Command.main(standalone_mode=False)` returns a value instead of exiting,
and its help formatter needs no styling dependency.
The problems are in how those objects are connected:

- `Context.obj` is an ambient mutable place.
  Parent callbacks write to it, and children read it back untyped.
- `ParamType.convert(value, param, ctx)` takes the context,
  so a converter is not a pure function.
- Registering a command mutates its group.

`typer` is shorter to write because it has no parameter objects to construct.
It derives the parser from a function's signature,
so one annotation has to express the parse type, the default,
whether the parameter is required, its help, and its completion.
What an annotation cannot say, a typer command cannot do.
The way out is `typer.main.get_command(app)`,
which returns a `click` object with `click`'s different model,
so you cannot keep typer's model for part of a command.

`without-cli` uses the shape that `without-web` uses for HTTP,
because the parts correspond closely:

| HTTP | CLI |
|---|---|
| path segments | subcommand path |
| path parameters | positional arguments |
| query parameters | options and flags |
| headers | environment variables and files |
| request body | stdin |
| status and body | exit code and the streams |
| OpenAPI | `--help`, man pages, completions |
| lifespan state | what a group builds for the commands beneath it |

The last row matters most.
A resource that commands share needs `@app.callback()` and `ctx.obj` in typer.
Here it is a typed argument to the handler,
like the `state` that a `without-web` handler receives.

## Tokens: one declaration, several consumers

A token is an `Extractor`:
a pure `Args -> V` function paired with the `Parameter` that describes it.

```python
tags = option(("-t", "--tag"), many(STR), summary="Repeatable.")
```

This one value parses `--tag`, renders its usage line,
and tells the parser whether `--tag` takes a value.
The three therefore cannot disagree.
Because a token is an ordinary value,
a `--verbose` shared by a dozen commands is one module-level name.

There are four kinds:

- `argument` is a positional.
- `option` is a named value.
- `flag` is a switch with no value, and yields a `bool`.
- `count` is a switch that counts its occurrences, so `-vvv` is `3`.

### Converters parse one string

A **`Converter`** is a `str -> V` parser
paired with the placeholder that names what it parses.
The package ships `STR`, `INT`, `FLOAT`, `BOOL`, `UUID`, and `PATH`.
`choice(SomeEnum)` builds one that accepts an enum's values
and yields its members.
To add your own, construct a `Converter`.
There is no registry to add it to.

A converter raises `ValueError` to reject a string.
The user then sees the parameter's name and the error's message, and not a traceback,
so write the message for them.
A standard library parser's own message describes Python
(`int("http")` says `invalid literal for int() with base 10: 'http'`).
To build on one, call the shipped converter's `parse`, which says what it wanted:

```python
def parse_port(text: str) -> int:
    port = INT.parse(text)  # "expected INT, got 'http'"
    if not 0 < port < 65536:
        raise ValueError(f"expected a port from 1 to 65535, got {port}")
    return port


PORT = Converter("PORT", parse_port)
```

A `ValueError` with no message reads as `expected PORT, got 'http'`,
from the converter's placeholder.

### Cardinalities say how many values

A **`Cardinality`** says how many values a token takes and what they become.
`once(INT)` is the only place that says a token is required,
takes one value, and yields an `int`,
so the help text cannot drift from the parser.
Positionals and options take the same four:

```python
argument("source", once(STR))  # SOURCE
argument("target", optional(STR))  # [TARGET], a `str | None`
argument("port", default(80, INT))  # [PORT], an `int` either way
argument("paths", many(STR))  # [PATHS...]
```

The parser assigns positionals in declaration order,
and a `many` argument takes everything that is left.
A `many` argument must therefore be the last positional,
and a required positional may not follow an optional one.
`command` raises a `DeclarationError` for either layout when you declare it.

### Combining tokens into one value

A command takes at most twenty tokens.
If you need more, or you want the values as one model,
`into(make, *tokens)` combines several tokens
into one that calls `make` with their values.
Otherwise bind tokens straight to handler parameters, which is shorter.

If `make` raises a `ValueError`, the command line is rejected
with a message that names every token you combined,
since a check across several of them can't say which one is wrong.
To name one, raise an `ExtractionError` with that `parameter`.
Any other exception from `make` is a bug, and `parse_argv` lets it propagate.

## Sources: the environment and secret mounts, at the same boundary

An option can name other places its value may come from, in precedence order:

```python
token = option(
    "--token",
    once(STR),
    sources=(FromFile(Path("/run/secrets/todos-token")), FromEnv("TODOS_TOKEN")),
)
```

A value on the command line overrides every source.
Without one, the first source that holds a value supplies it.
Both go through the same cardinality and converter,
so a value from a Kubernetes secret mount is validated
exactly as one typed at a shell.
`--help` lists each option's sources, since they are part of the token.

`FromFile` handles two properties of mounted secrets:

- **It strips surrounding whitespace by default.**
  A mounted secret often ends in a newline,
  and a credential with one on the end fails authentication
  far from the cause.
- **It treats a missing file as an absent value.**
  The option's cardinality then decides what that means:
  `once` rejects the command line, and `default` supplies its value.
  A file that exists but cannot be read raises.

### Every invocation reads every mount

`run` reads the files, and the parser does not.
`run` collects the paths that the whole tree names (`source_paths`),
reads each one once, and passes the contents to `parse_argv`.
Parsing stays pure, and a test supplies a mapping instead of a filesystem.

The cost is that an invocation reads files it does not need.
`todos status` reads the password file that the `db` group declares.
The paths are known before parsing, but the selected command is not,
so reading only what a command needs would put file access inside the parser.

## Commands are values; assembly is explicit

`@command(name, *tokens)` returns an `Arm` and registers nothing,
as `@get` in `without-web` returns a `Route`.

The handler's first argument is the state that its enclosing group built.
Each token then supplies one argument, in order.
The overloads tie those types,
so pairing `argument("id", once(INT))` with a handler that expects a `str`
is a mypy error, with no runtime introspection.

An arm carries its own name, tokens, usage, and behavior.
A package can therefore ship one, and an application can place it
anywhere in its tree with one edit:

```python
def db_commands[T](name: str, state: ...) -> Arm[T]:
    return group(name, option("--dsn", once(STR)), state=state, commands=(migrate, vacuum))
```

## The shell is the layer above the root, so there is no root

Commands often share a resource, such as a client or a database connection,
that is built from their group's options.
A group's `state` builds it.
`state` is an async context manager that takes the parent's state
and the group's own parsed options.
It is entered only when a command beneath the group is selected,
and exited when that command returns.
`todos db --dsn ... migrate` opens the database,
and `todos status` never touches it.
The command receives an open, typed client
that it did not open and does not close.

A group without `state` is a namespace:
its commands receive the parent's state unchanged.
A group that declares options must have a `state` to receive them.

### The top of the tree is an ordinary group

The top-level group's parent is `run`, which supplies `Streams`.
A program is therefore an `Arm[Streams]`,
and `run` passes it the streams as a group passes state to its commands.
In the program on [alternatives](alternatives.md),
the chain of states is `Streams -> Session -> Database`.

This has three effects:

- **A CLI with no shared resource declares no `state`.**
  Its commands receive the `Streams` directly,
  as in `async def greet(streams: Streams, name: str)`.
- **`run` takes no state factory.**
  It already holds what the top-level group starts from.
- **A command has one context parameter,**
  and not separate ones for the streams and the state.

### Carrying the streams in your state

The cost of that design falls on your state type.
A command can write output only through the state it receives,
so the state has to carry the streams.
It can extend `Streams` or hold a value that does:

```python
@dataclass(frozen=True, slots=True)
class Session(Streams):  # extend: `session.stdout` works directly
    client: Client


@dataclass(frozen=True, slots=True)
class Database:  # or hold: `db.session.stdout`
    session: Session
    dsn: str
```

If you forget, mypy reports it in the handler,
because the state has no `.stdout`.
Build the state in one place that names every field it copies,
such as a `@classmethod` factory, and don't splat the parent's fields.
A reader can then see what crosses.

### What the type checker checks

The type checker matches what `state` builds
against what the commands beneath it accept:

- A command that wants a `Session` is an error
  under a group whose `state` builds something else.
- Two commands that want different states are an error
  in a group with a `state`.
  In a group without one, the error appears where you use the group:
  as an argument to `run`, for example.

No annotation is needed for either.
In `without-web`, by contrast, an unannotated `Router(routes=(...))`
whose handlers disagree is accepted.
The error appears at `make_asgi_app`, as a type parameter it cannot infer,
so annotate the router (`router: Router[State] = ...`)
to get the error on the route.

## Parsing is total, pure, and finishes before anything opens

`parse_argv(app, argv=..., env=..., files=..., answered=...)` returns
one of three outcomes:

- `Bound`: a valid invocation, ready to run.
- `Answered`: the parser met a spelling you asked it to stop at,
  such as `--help`.
- `Rejected`: a bad command line, with a message and the relevant usage.

It never exits or prints, and it does not raise for a bad command line.
Every input is an argument, so a test needs no process, no `sys.argv`,
no `os.environ`, and no filesystem.

`parse_argv` parses every value on the command line, at every level,
before it returns.
A `Bound` therefore proves that the whole invocation is valid,
and a program never opens a database for a command line that cannot run.
This is why a handler receives the state as a parameter
and there is no `state()` token.
Such a token could not be read until the resource existed,
so a `Bound` would prove nothing.

### How options and positionals are matched

An option belongs to the level where it is written.
A level that has subcommands stops at the first bare token,
which is the subcommand's name.
`todos --verbose db --dsn x migrate` is therefore unambiguous,
and neither level knows the other's options.
For the same reason a group cannot declare positionals,
and `group` raises a `DeclarationError` if you try.

The parser supports these conventions:

- `--` ends option parsing.
- `-abc` is three short flags.
- `-tvalue`, `-t value`, `--tag value`, and `--tag=value` all set a value.
- `--help` works even when a required option is missing.

## Help is a value

`usage(path)` turns a path through the command tree into a `Usage` value.
It is a pure function that merges the level's own parameters
with those its ancestors declared.

`render` turns a `Usage` into plain text,
with no color and no width detection.
An application can render the same value another way:
as Markdown, a man page, a completion script, or colored terminal output.
The styling library is then the application's choice,
and `without-cli` has no runtime dependencies.
typer, by contrast, bundles `rich`.

## Streams are injected

`Streams` holds `stdin`, `stdout`, and `stderr`.
A command receives it directly or through its group's state
(see [above](#carrying-the-streams-in-your-state)).
A command's output is only what the command writes.
A test passes the streams from `Streams.captured()` and reads the buffers,
with no patched globals and no subprocess.

### Reading input as it arrives

`stdin` is an `Iterable[str]` of chunks, not a string.
A filter that reads a pipe should see each line when it arrives,
and not wait for the writer to finish.
Iterating the real `sys.stdin` yields lines.
A test supplies a list or a generator, and so controls the order of arrival.
Like the inbound stream in `without-web`, it can be read only once.

Chunks from other iterables can split anywhere.
`lines` splits them again at line endings, for a command that works per line.

Iterating `sys.stdin` blocks the event loop.
That is fine for most commands, which have nothing else to do.
A command that does concurrent work should wrap it in
[`stream_from_blocking`](../without-streams/index.md),
which iterates on a worker thread
and passes the values across a bounded queue.
`stdin` is a plain iterable so that other commands do not pay for the thread
and `without-cli` does not depend on `without-streams`.

### Showing output as it is written

`Writer` requires a `flush` method.
Python block-buffers stdout when it is a pipe,
so a long-running command's progress would otherwise appear all at once
when the command exits.
Only the command knows when its output should be visible, so it calls `flush`.

## Commands are always async

A command is always an `async def`, for the same reason as a `without-web` handler:
it has to be able to `await` I/O.

`run` is synchronous, and it starts the only event loop in this package.
It does so only after `parse_argv` returns a `Bound`,
so `--help` and usage errors never start one.

## The shell is one function

```python
def main() -> int:
    return run(app)


if __name__ == "__main__":
    raise SystemExit(main())
```

`run` is the only function in this package that reads `sys.argv`,
the environment, or a file, or that starts an event loop.
The arguments, the environment, the file contents, and the streams
are parameters that default to the real ones, so a test can supply its own.
`run` returns an exit code and does not exit,
so your code can continue after a command finishes.

`run` decides where output goes and what the exit code is:

| Outcome | Written to | Exit code |
|---|---|---|
| help or a version | stdout | `0` |
| a bad command line | stderr | `2` |
| a command that ran | wherever the command writes | the command's return value |

To decide differently, call `parse_argv` and match on its outcome yourself.
That replaces `run` and nothing else.

## The parser stops; the shell decides

`parse_argv` gives `--help` no meaning.
`run` lists the conventional spellings and says what each one does:

```python
ANSWERED = ("-h", "--help", "--version")

match parse_argv(app, argv=argv, answered=ANSWERED):
    case Answered(spelling) as answer if spelling in HELP:
        streams.stdout.write(render(answer.usage))
```

`answered` lists the spellings that should stop the parser.
When it meets one, it returns an `Answered`
with that spelling and the level it was written at.
Without the list, `parse_argv(app, argv=["--help"])` rejects `--help`
as an unknown option.

If you want `-?`, a `help` subcommand, `--license`, or no such flags at all,
pass your own list and write your own version of `run`.

### Why `--help` is not a token

The parser has to be the one that stops, for two reasons:

- Only the parser knows whether a string is a flag
  or the value of the option before it.
- Tokens are read after the whole command path is parsed.
  `todos db migrate --help` would already have failed,
  because the `--dsn` you were asking about is missing.

### Versions belong to a level

`run` responds to `--version` with the `version` of the level it was written at:

```python
app = group("todos", commands=(add, db), version="todos 1.4.2")
```

`todos --version` reports the application's version,
and `todos db --version` reports that of the package that shipped the `db` arm.

- If a level declares no `version`, `run` rejects `--version` there
  as an unknown option.
- If a level declares its own option named `--version`, `--help`, or `-h`,
  that option takes precedence.
- If a command line has several of these spellings,
  the parser stops at the first one from the left.

## What is deliberately absent

- **Styling, prompts, progress bars, and spinners.**
  Use another library beside this one.
  A command's output is text that it writes to a stream it was given,
  so nothing here gets in the way.
- **Shell completion.**
  `Node` carries every level's parameters and children,
  which is enough to derive completions from, but nothing does so.
  The candidates should be a value, with each shell's script a rendering of it.
- **Abbreviated options, `--no-` negation,
  and a parent's options written after a subcommand.**
  Each is an established convention, and none is implemented.
- **A converter's placeholder in the help text.**
  `--profile` shows as `--profile PROFILE`,
  even though `choice(Profile)` names itself `[dev|prod]`,
  because usage derives the placeholder from the option's name.
  A rejection from a shipped converter uses the converter's.
  Pass `metavar=` to override the usage line.
- **The right level's usage when a value is rejected.**
  If an ancestor's option has a bad value,
  the `Rejected` still carries the usage of the selected command.
  Values are parsed for the whole path at once,
  and the error does not record the level.
- **Streams for a state that does not carry them.**
  A state that wants to write must extend `Streams` or hold one
  (see [above](#carrying-the-streams-in-your-state)).
