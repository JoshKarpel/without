# without-cli

Command-line parsing as values.
A token is one declaration that parses an argument,
describes it in the help, and gives the handler a typed value.
A command is a value you can pass around, so declaring one registers nothing.
Parsing is a pure function from argv to an outcome,
so it never prints or exits the process.

```python
@dataclass(frozen=True, slots=True)
class Session(Streams):
    client: Client


@command("add", argument("text", once(STR)), option(("-t", "--tag"), many(STR)), summary="Add a todo.")
async def add(session: Session, text: str, tags: tuple[str, ...]) -> int:
    todo = await session.client.create(text, tags)
    session.stdout.write(f"{todo.id}\n")
    return 0


app = group("todos", verbose, endpoint, state=session, commands=(add, show, db))

if __name__ == "__main__":
    raise SystemExit(run(app))
```

- **Commands share a typed resource through their group.**
  `state` is an async context manager,
  entered only when a command beneath the group is selected.
  The command receives a client that it did not open and does not close,
  and the type checker verifies that the two match.
- **The top of the tree is an ordinary group.**
  Its parent is `run`, which supplies the standard streams as a `Streams` value.
  A CLI with no shared resource declares no `state`,
  and its commands receive the `Streams` directly.
- **An option can also read the environment or a mounted secret.**
  `sources=(FromFile(...), FromEnv(...))` lists where to look
  when the command line omits the option.
  Those values get the same validation as typed ones.
- **Help is a `Usage` value.**
  Plain text is the one rendering that ships,
  so the package has no styling library and no runtime dependencies.
- **Tests need no subprocess.**
  Pass the streams from `Streams.captured()` and read the output back.

The [`without-cli` guide](https://without.help/without-cli/)
covers all of this, and what is deliberately absent.
[Alternatives](https://without.help/without-cli/alternatives/)
has the same program written against argparse, click, and typer.
The [API reference](https://without.help/without-cli/reference/)
lists everything the package exports.
