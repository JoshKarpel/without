# without

`without` is a family of small Python packages for building asyncio programs
out of streams of events and the stateful processors that consume them.

ASGI apps, Kafka consumers, asyncio protocols, and config reloaders
have similar shapes, and you can't plug one into another,
because none of them names the layer they share.
`without` names it: three small interfaces that you write against.
Pieces written independently then compose,
and your own code keeps the control flow, as it would with a library.

I/O is kept out of the logic rather than banned.
Sources produce events at the edge of the program,
long-lived state is read as its latest value,
and an effect completes inside the step that starts it.
You can test each part by passing it different arguments.

The packages cover HTTP servers, clients, and routing, HTML and static sites,
command-line parsing, file watching, logging, and durable workflows.
[The documentation](https://without.help/#the-packages) lists all of them,
with a guide and an API reference for each.
[`PHILOSOPHY.md`](PHILOSOPHY.md) explains the design:
thin layers that you can use, combine, and replace one at a time.

## Layout

This is a [`uv`](https://docs.astral.sh/uv/) workspace.
Each `without*` directory in [`packages/`](packages) is one distribution
with its own top-level import, and there are no namespace packages.
All of them are released together at one version.

Two directories are never published.
`packages/integration` holds example applications,
and tests that exercise several packages together.
`packages/benchmarks` measures them against other libraries.

The [package dependency graph](https://without.help/architecture/package-graph/)
shows which packages depend on which.

## Development

```bash
uv sync
just test        # start the services in compose.yaml, then mypy + pytest
just durations   # profile the suite (slowest fixtures, setup, calls, teardown)
just docs        # serve the documentation site with live reload
```

Some tests need a real Redis or Postgres.
`just test` starts both from [`compose.yaml`](compose.yaml)
with [Docker](https://www.docker.com) or [Podman](https://podman.io),
whichever it finds, and stops them when it exits.
If you have neither installed, those tests are skipped.
