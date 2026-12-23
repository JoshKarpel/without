# Alternatives

This page compares `without-cli`
with the three parsers a Python program usually reaches for:
[argparse](https://docs.python.org/3/library/argparse.html)
in the standard library, [click](https://click.palletsprojects.com/),
and [typer](https://typer.tiangolo.com/).
It is built around one program written four times.
A feature list would hide what decides the experience.
That is how much you type per parameter,
what the type checker catches before you run the program,
and where a shared resource can live.

The measurements use Python 3.14, click 8.4, and typer 0.27.
Every spelling is the shortest _equivalent_ one.
A shorter spelling that also changes behavior does not count:
click's `--debug/--no-debug` adds a negation that the others lack.

The libraries differ in what they treat as the declaration of a parameter:

- **argparse** builds a mutable parser through method calls.
- **click** constructs parameter objects,
  and attaches them to a function through decorators and registration.
- **typer** introspects a function's signature.
  The annotation is the only place to say anything about a parameter,
  so it carries five things at once.
- **without-cli** uses an ordinary value.
  You can name `option(("-t", "--tag"), many(STR))`, share it,
  and pass it to `command`,
  whose overloads tie it to the handler parameter it fills.

## The same program, four ways

The program is a `todos` CLI with these parts:

- a counted `-v`, and an `--endpoint` that falls back to the environment;
- an `add` command with a positional and a repeatable `-t/--tag`;
- an `ls` command with an `int` option;
- a nested `db` group whose `--dsn` reaches only the commands under it.

All four versions talk to the same `Client`.
Its `connect` is an async context manager,
as it would be for a CLI that calls an async HTTP client or a database.

### without-cli

```python
verbose = count(("-v", "--verbose"), summary="Raise log level; repeat for more.")
endpoint = option(
    "--endpoint",
    default("http://localhost:8000", STR),
    sources=(FromEnv("TODOS_ENDPOINT"),),
    summary="Todos service base URL.",
)


@dataclass(frozen=True, slots=True)
class Session(Streams):
    client: Client
    verbosity: int


@dataclass(frozen=True, slots=True)
class Database:
    session: Session
    dsn: str


@command("add", argument("text", once(STR)), option(("-t", "--tag"), many(STR)), summary="Add a todo.")
async def add(session: Session, text: str, tags: tuple[str, ...]) -> int:
    session.stdout.write(f"{await session.client.create(text, tags)}\n")
    return 0


@command("ls", option("--limit", default(10, INT)), summary="List todos.")
async def ls(session: Session, limit: int) -> int:
    for todo in await session.client.list(limit):
        session.stdout.write(f"{todo}\n")
    return 0


@command("migrate", summary="Apply migrations.")
async def migrate(db: Database) -> int:
    db.session.stdout.write(f"migrated {db.dsn}\n")
    return 0


@asynccontextmanager
async def session(streams: Streams, verbosity: int, base: str) -> AsyncIterator[Session]:
    async with Client.connect(base) as client:
        yield Session(
            stdin=streams.stdin,
            stdout=streams.stdout,
            stderr=streams.stderr,
            client=client,
            verbosity=verbosity,
        )


@asynccontextmanager
async def database(session: Session, dsn: str) -> AsyncIterator[Database]:
    yield Database(session=session, dsn=dsn)


app = group(
    "todos",
    verbose,
    endpoint,
    state=session,
    commands=(
        add,
        ls,
        group("db", option("--dsn", once(STR)), state=database, commands=(migrate,)),
    ),
)

if __name__ == "__main__":
    raise SystemExit(run(app))
```

### click

```python
@click.group()
@click.option("-v", "--verbose", count=True, help="Raise log level; repeat for more.")
@click.option(
    "--endpoint",
    default="http://localhost:8000",
    envvar="TODOS_ENDPOINT",
    show_envvar=True,
    help="Todos service base URL.",
)
@click.pass_context
def todos(ctx: click.Context, verbose: int, endpoint: str) -> None:
    # The client cannot be opened here: `connect` is an async context manager and
    # the callback is sync, so entering it would need a loop that outlives this
    # function. Each leaf opens its own instead.
    ctx.obj = {"verbosity": verbose, "endpoint": endpoint}


@todos.command(help="Add a todo.")
@click.argument("text")
@click.option("-t", "--tag", "tags", multiple=True)
@click.pass_obj
def add(obj: dict[str, object], text: str, tags: tuple[str, ...]) -> None:
    async def go() -> None:
        base = obj["endpoint"]
        assert isinstance(base, str)
        async with Client.connect(base) as client:
            click.echo(await client.create(text, tags))

    asyncio.run(go())


@todos.command(help="List todos.")
@click.option("--limit", default=10)
@click.pass_obj
def ls(obj: dict[str, object], limit: int) -> None:
    async def go() -> None:
        base = obj["endpoint"]
        assert isinstance(base, str)
        async with Client.connect(base) as client:
            for todo in await client.list(limit):
                click.echo(todo)

    asyncio.run(go())


@todos.group()
@click.option("--dsn", required=True)
@click.pass_obj
def db(obj: dict[str, object], dsn: str) -> None:
    obj["dsn"] = dsn


@db.command(help="Apply migrations.")
@click.pass_obj
def migrate(obj: dict[str, object]) -> None:
    click.echo(f"migrated {obj['dsn']}")


if __name__ == "__main__":
    todos()
```

### typer

```python
app = typer.Typer()
db_app = typer.Typer()
app.add_typer(db_app, name="db")


@app.callback()
def todos(
    ctx: typer.Context,
    verbose: Annotated[int, typer.Option("-v", "--verbose", count=True, help="Raise log level; repeat for more.")] = 0,
    endpoint: Annotated[
        str, typer.Option(envvar="TODOS_ENDPOINT", show_envvar=True, help="Todos service base URL.")
    ] = "http://localhost:8000",
) -> None:
    ctx.obj = {"verbosity": verbose, "endpoint": endpoint}


@app.command(help="Add a todo.")
def add(
    ctx: typer.Context,
    text: str,
    tag: Annotated[list[str] | None, typer.Option("-t", "--tag")] = None,
) -> None:
    async def go() -> None:
        async with Client.connect(ctx.obj["endpoint"]) as client:
            typer.echo(await client.create(text, tuple(tag or ())))

    asyncio.run(go())


@app.command(help="List todos.")
def ls(ctx: typer.Context, limit: int = 10) -> None:
    async def go() -> None:
        async with Client.connect(ctx.obj["endpoint"]) as client:
            for todo in await client.list(limit):
                typer.echo(todo)

    asyncio.run(go())


@db_app.callback()
def db(ctx: typer.Context, dsn: Annotated[str, typer.Option()]) -> None:
    ctx.obj["dsn"] = dsn


@db_app.command(help="Apply migrations.")
def migrate(ctx: typer.Context) -> None:
    typer.echo(f"migrated {ctx.obj['dsn']}")


if __name__ == "__main__":
    app()
```

### argparse

```python
def build() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="todos")
    parser.add_argument("-v", "--verbose", action="count", default=0, help="Raise log level; repeat for more.")
    parser.add_argument(
        "--endpoint",
        default=os.environ.get("TODOS_ENDPOINT", "http://localhost:8000"),
        help="Todos service base URL. [env: TODOS_ENDPOINT]",
    )
    subs = parser.add_subparsers(dest="command", required=True)

    add = subs.add_parser("add", help="Add a todo.")
    add.add_argument("text")
    add.add_argument("-t", "--tag", dest="tags", action="append", default=[])

    ls = subs.add_parser("ls", help="List todos.")
    ls.add_argument("--limit", type=int, default=10)

    db = subs.add_parser("db")
    db.add_argument("--dsn", required=True)
    db_subs = db.add_subparsers(dest="db_command", required=True)
    db_subs.add_parser("migrate", help="Apply migrations.")

    return parser


async def dispatch(args: argparse.Namespace, out: TextIO) -> int:
    if args.command == "db":
        out.write(f"migrated {args.dsn}\n")
        return 0
    async with Client.connect(args.endpoint) as client:
        if args.command == "add":
            out.write(f"{await client.create(args.text, tuple(args.tags))}\n")
            return 0
        for todo in await client.list(args.limit):
            out.write(f"{todo}\n")
        return 0


def main(argv: Sequence[str] | None = None) -> int:
    return asyncio.run(dispatch(build().parse_args(argv), sys.stdout))
```

The `without-cli` version is the longest of the four.
Two thirds of its extra lines are the `Session` and `Database` dataclasses.
The other three replace those types with something untyped:
a `dict` in click and typer, and a `Namespace` in argparse.
click and typer also open the client once per command
instead of once per invocation.
The rest of this page is about that trade.

argparse pays its own cost in `dispatch`.
Every field on `Namespace` is untyped,
and the subcommand arrives as a string to branch on.
The branch and the declaration it depends on are in different functions,
and nothing ties them together.

## What one parameter costs

This table has the shortest equivalent spelling of seven kinds of parameter:

| | without-cli | click | typer | argparse |
|---|---|---|---|---|
| required `str` positional | `argument("text", once(STR))` | `@click.argument("text")` | `text: str` | `p.add_argument("text")` |
| `int` option with a default | `option("--limit", default(10, INT))` | `@click.option("--limit", default=10)` | `limit: int = 10` | `p.add_argument("--limit", type=int, default=10)` |
| boolean flag | `flag("--debug")` | `@click.option("--debug", is_flag=True)` | `debug: bool = False` | `p.add_argument("--debug", action="store_true")` |
| repeatable option, short and long | `option(("-t", "--tag"), many(STR))` | `@click.option("-t", "--tag", "tags", multiple=True)` | `tag: Annotated[list[str] \| None, typer.Option("-t", "--tag")] = None` | `p.add_argument("-t", "--tag", dest="tags", action="append", default=[])` |
| counted flag, short and long | `count(("-v", "--verbose"))` | `@click.option("-v", "--verbose", count=True)` | `verbose: Annotated[int, typer.Option("-v", "--verbose", count=True)] = 0` | `p.add_argument("-v", "--verbose", action="count", default=0)` |
| option with an environment fallback | `option("--endpoint", default("http://x", STR), sources=(FromEnv("E"),))` | `@click.option("--endpoint", default="http://x", envvar="E", show_envvar=True)` | `endpoint: Annotated[str, typer.Option(envvar="E", show_envvar=True)] = "http://x"` | `p.add_argument("--endpoint", default=os.environ.get("E", "http://x"))` |
| option with a secret-file fallback | `option("--token", once(STR), sources=(FromFile(Path("/run/secrets/t")),))` | read the file yourself | read the file yourself | read the file yourself |

These are the characters typed for the first six kinds,
which all four can express:

| without-cli | click | typer | argparse |
|---|---|---|---|
| 208 | 269 | 264 | 315 |

typer has both the shortest spellings in the table and the longest.
When an annotation needs no configuration,
`limit: int = 10` is the shortest of the four.
Once a parameter needs a short alias, a count, or repetition,
the configuration has to go in `Annotated`.
The repeatable option takes 34 characters in `without-cli` and 68 in typer,
and the counted flag takes 26 against 72.
typer is therefore shortest for the first two rows,
and longest or second longest for the fourth, fifth, and sixth.

Three rows also differ in behavior:

- **The required positional.**
  `once(STR)` costs six characters more than `STR` would.
  In exchange, a positional also accepts `optional(STR)`,
  `default("x", STR)`, and `many(STR)`,
  with no separate function for each.
- **The boolean flag.**
  typer's spelling also gives you a `--no-debug` negation.
  `flag` has none.
- **The secret file.**
  Reading a mounted Kubernetes secret is a `sources=` entry in `without-cli`.
  In the other three you write the file handling yourself,
  and the value does not go through the code that validates the command line.

## What the type checker catches

These are three mistakes in which a handler reads something
other than what its command declares:

```python
# A: the token parses a str, the handler declares an int.
@command("add", argument("text", once(STR)), option(("-t", "--tag"), many(STR)))
async def add(streams: Streams, text: int, tags: tuple[str, ...]) -> int: ...


# B: the tokens are declared in the other order from the handler's parameters.
@command("swap", argument("count", once(INT)), argument("name", once(STR)))
async def swap(streams: Streams, name: str, count: int) -> int: ...


# C: a handler parameter with no token behind it.
@command("extra", argument("text", once(STR)))
async def extra(streams: Streams, text: str, missing: str) -> int: ...
```

`mypy --strict` reports all three, with no runtime introspection:

```text
probe.py:2: error: Argument 1 has incompatible type "Callable[[Streams, int, tuple[str, ...]], Coroutine[Any, Any, int]]"; expected "Callable[[Streams, str, tuple[str, ...]], Awaitable[int]]"  [arg-type]
probe.py:7: error: Argument 1 has incompatible type "Callable[[Streams, str, int], Coroutine[Any, Any, int]]"; expected "Callable[[Streams, int, str], Awaitable[int]]"  [arg-type]
probe.py:12: error: Argument 1 has incompatible type "Callable[[Streams, str, str], Coroutine[Any, Any, int]]"; expected "Callable[[Streams, str], Awaitable[int]]"  [arg-type]
```

In click, the same mistakes produce no errors from the same checker.
click's parameter declarations and the handler's annotations
are two independent statements,
so nothing checks one against the other.
Mistake B cannot happen, because click passes values by name.
The other two appear at runtime:

```text
add   -> TypeError('can only concatenate str (not "int") to str')
extra -> TypeError("extra() missing 1 required positional argument: 'missing'")
```

typer cannot express mistakes A or B.
It has one declaration,
so the checker and the parser have nothing to disagree about.
That is the main strength of deriving a parser from a signature.

argparse gives nothing a type.
`Namespace` attributes are dynamic,
so `args.text + 1` and `args.missing` both pass the checker
and fail at runtime.

## Where a resource lives

A CLI usually has one client, pool, or connection
that every command under a group needs,
built from that group's own options.
This is where the libraries differ most.

### In without-cli

The resource is the group's `state`.
It is an async context manager that takes the parent's state
and the group's parsed options,
and it is entered only when a command beneath the group is selected.
`todos db --dsn ... migrate` opens the database, and `todos ls` never touches it.

The handler receives the state with its type.
The type checker verifies the chain `Streams -> Session -> Database`
where you assemble the tree,
so you cannot place a command that wants a `Session`
under a group that builds something else.

### In click and typer

Neither has an equivalent, because the group callback is synchronous.
click's `Context.with_resource` can hold a resource open for a command,
but it takes an `AbstractContextManager`.
An async resource needs an event loop that outlives the callback.
You would have to drive an `AsyncExitStack` yourself
and close it from `Context.call_on_close`.

The versions above avoid that:
each command opens its own client and calls `asyncio.run`.
A resource that should last for the invocation lasts for one command instead.
Whatever the callback does pass down goes through `ctx.obj`,
an untyped mutable object that the parent writes and the child reads.

### In argparse

argparse has no callback.
The resource and the dispatch both go
in whatever function you write after `parse_args`.

## The register

| | without-cli | click | typer | argparse |
|---|---|---|---|---|
| Parser is a value, no registration | yes | parameters are values, groups register | no | no |
| Parse without exiting the process | [`parse_argv`](index.md#parsing-is-total-pure-and-finishes-before-anything-opens) returns an outcome | `main(standalone_mode=False)` | via `typer.main.get_command` | `parse_args` exits on error by default |
| Which spellings show help | [`run`'s list](index.md#the-parser-stops-the-shell-decides), not the parser's | [`help_option_names`](https://click.palletsprojects.com/en/stable/api/#click.Context) | same as click | `-h` and `--help`, or none with [`add_help=False`](https://docs.python.org/3/library/argparse.html#add-help) |
| Handler and declaration checked against each other | yes, statically | no | not applicable (one declaration) | no |
| Typed state built per group | [yes](index.md#the-shell-is-the-layer-above-the-root-so-there-is-no-root) | `ctx.obj`, untyped, sync only | `ctx.obj`, untyped, sync only | no |
| `async` commands | always | no; run a loop yourself | no; run a loop yourself | no |
| Streams injected rather than global | [yes](index.md#streams-are-injected) | `CliRunner` patches them for tests | same as click | no |
| Environment variable fallback | [`FromEnv`](index.md#sources-the-environment-and-secret-mounts-at-the-same-boundary) | `envvar=` | `envvar=` | hand-written |
| File (secret mount) fallback | [`FromFile`](index.md#sources-the-environment-and-secret-mounts-at-the-same-boundary) | no | no | no |
| Help text from the handler's docstring | yes, when `summary=` is omitted | yes | yes | no |
| Choice or enum values | `choice` over an `Enum` | `click.Choice` | `Enum` annotation | `choices=` |
| Bounded numbers, path existence checks | no; write a `Converter` | `IntRange`, `click.Path` | same as click | `type=` callable |
| Converter's own placeholder shown in usage | no; the option's name is used | yes | yes | `metavar=` |
| Shell completion | no | yes, per-shell eval | yes, plus `--install-completion` | no |
| `--version` | `version=` on a level, read by `run` | `version_option` | `--version` callback | `action="version"` |
| `--no-` negation for flags | [no](index.md#what-is-deliberately-absent) | `--x/--no-x` | from a `bool` annotation | `BooleanOptionalAction` |
| Optional positional | `argument(name, optional(...))` | `required=False` | default value | `nargs="?"` |
| Prompts, progress bars, color | no, by [design](index.md#help-is-a-value) | yes | yes, via rich | [colored help](https://docs.python.org/3/library/argparse.html#color) only |
| Runtime dependencies | none | none | click, rich, shellingham | none |

One row is a limit of `without-cli` and not a deliberate choice.
A `Converter` carries the `metavar` that names what it parses,
and `choice(Profile)` puts `[dev|prod]` there.
A rejection message shows it, but the help does not,
because usage derives an option's placeholder from the option's own name:

```text
Options:
  --profile PROFILE    [required]

app deploy: --profile: expected [dev|prod], got 'nope'
```

The help and the error disagree about one declaration,
which is what [tokens](index.md#tokens-one-declaration-several-consumers)
are meant to prevent.
click and typer show the converter in both (`--limit INTEGER`,
`--profile [dev|prod]`).
argparse shows the option's own name, as `without-cli` does.

The guide gives the reasoning for the other missing features
under [what is deliberately absent](index.md#what-is-deliberately-absent).

## What each one is better at

- **argparse** is in the standard library, which is often decisive.
  For a script with two flags, none of the others is worth a dependency.
- **click** is the most mature.
  Its parameter types, test runner, completion, and ecosystem
  are things that `without-cli` lacks or has less of,
  and it needs no runtime dependencies to provide them.
  Its cost is in how the parts connect.
  `Context.obj` is an ambient mutable place.
  `ParamType.convert(value, param, ctx)` takes the context,
  so a converter is not a pure function.
  Registering a command mutates its group.
- **typer** is the shortest way to put a command line on an existing function,
  and its completion support is the best of the four.
  Its limit is the annotation: what an annotation cannot say, you cannot say.
  The way out, `typer.main.get_command(app)`,
  leads to click's model and not to a lower level of typer's own.
- **without-cli** suits commands that share a typed resource,
  values that come from mounted files as well as the environment,
  and a parser that you want to test, ship,
  or place in someone else's tree as a value.
  It costs a longer file and a smaller set of features.
