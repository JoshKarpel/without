# benchmarks

This package measures `without` in two ways:

- **Under load.**
  The harness runs a whole application in a server process
  and compares it with the same application on FastAPI.
- **In process.**
  Each of the other benchmarks times one package
  against the libraries a project might use instead.

It is never published.
Its name is outside the `without*` family that the publish workflow uploads,
and a `Private :: Do Not Upload` classifier makes PyPI reject it
if it is uploaded anyway.

## The load benchmark

A measurement is only useful if you can say what caused it.
An application's speed combines two independent parts:
the **application framework**, which produces an ASGI app,
and the **server**, which can drive any ASGI app.
So the harness measures every framework under every server,
with the same application code in each:

- **The domain logic is shared.**
  Both frameworks import `integration.todos.core`,
  which parses a body, folds the immutable list, and renders a todo.
  A measured difference is therefore the framework and the server.
  Neither application saves anything after a request:
  creating a todo returns the todo that would have been created.
  The applications are in `benchmarks.todos.apps`,
  and the servers are in `benchmarks.todos.servers`.
- **Every pairing runs.**
  There are two frameworks and three servers,
  and each pairing is a server process reached over a real TCP socket.

| Server | Event loop | HTTP parsing |
|---|---|---|
| `without-http` | stdlib `asyncio` | `h11` |
| `without-http-uvloop` | uvloop | `h11` |
| `uvicorn` | uvloop | `httptools` |

To see what a framework costs, compare two frameworks on one server.
To see what a server costs, compare two servers with one framework.
The two `without-http` servers differ only in the event loop.
`without-http` leaves starting the loop to its caller,
so the uvloop version changes only the entrypoint.

Each framework has a default server, the one it is normally deployed under:
`without-http` for without-web, and uvicorn for FastAPI.

## Methodology

- **The load generator runs in its own process.**
  If generating load took CPU from the server,
  the results would measure both.
  So [`vegeta`](https://github.com/tsenart/vegeta), a compiled Go program,
  generates the load.
  `harness.py` only starts and stops processes,
  and waits for the server to be ready with `without-http`'s own client.
- **Requests arrive at a constant rate.**
  A generator with a fixed number of connections waits for each response
  before it sends the next request, so it stops sending while the server stalls.
  The worst latencies then never enter the sample,
  a mistake known as
  [coordinated omission](https://github.com/giltene/wrk2/blob/44a94c17d8e6a0bac8559b53da76848e430cb7a7/README.md?plain=1#L303-L309).
  vegeta sends at a fixed `-rate` whether or not responses have arrived.
- **Each run sweeps several rates.**
  The result is a curve of latency against throughput.
  Read it for the rate at which each stack's p99 and p99.9 latencies
  start to climb, which a single rate can't show.
  `--saturate` adds one rate chosen to be over capacity.
  Read that run as the highest throughput the server reached,
  not as a latency measurement.
- **Profiling samples the server from outside.**
  With `--profile`, Tachyon, CPython 3.15's
  [sampling profiler](https://docs.python.org/3.15/library/profiling.sampling.html),
  launches the server and samples it.
  Nothing is added to the code being measured.

### How profiling is set up

Tachyon launches the server rather than attaching to it.
Linux's Yama `ptrace_scope=1` setting, a common default,
lets a process trace only its own descendants,
so launching needs no `sudo` and no change to that setting.

Each rate gets its own profile,
because the busiest code can differ between light load and overload.

Tachyon samples only while a thread is running Python (its GIL mode),
so time the event loop spends waiting for I/O doesn't count.
The harness also passes `--blocking`, which pauses the server for each sample.
Without it, about a sixth of samples fail, and unevenly across frames.
The pauses slow the server,
so don't compare a profiled run's latency with an unprofiled one's.

## Prerequisites

`uv` installs the Python dependencies.
[`mise`](https://mise.jdx.dev/) installs the `vegeta` binary,
at the version the repository's `mise.toml` names:

```bash
mise install        # vegeta (load generator)
```

## Running

```bash
# Sweep without-web's list endpoint on its default server (without-http).
uv run python -m benchmarks.harness without --endpoint list

# The same framework on the *other* server: one cross cell of the matrix.
uv run python -m benchmarks.harness without --endpoint list --server uvicorn

# The FastAPI peer, the write path, custom rates, and a saturation ceiling,
# with a flamegraph of the server.
uv run python -m benchmarks.harness fastapi --endpoint create \
    --rate 2000 --rate 8000 --saturate 40000 --profile

# The same list endpoint over HTTP/2 cleartext instead of HTTP/1.1.
uv run python -m benchmarks.harness without --server without-http --endpoint list --h2c
```

The positional argument is the framework, `without` or `fastapi`.
`--server` is one of the servers in the table above,
and defaults to the framework's own.

`--h2c` sends HTTP/2 without TLS, with no HTTP/1.1 upgrade first.
`without-http` recognizes it from the connection's first bytes.
uvicorn speaks only HTTP/1.1 and refuses it.

`--endpoint` is one of these:

- `list` sends `GET /todos`.
- `show` sends `GET /todos/2`.
- `create` sends `POST /todos`.

### Results

Results go to `results/`, which git ignores.
Each file is named for its settings,
`{framework}+{server}-{endpoint}-r{rate}-[h2c-]d{duration}s[-prof]`,
so runs with different settings don't overwrite each other.
A `--saturate` run has `saturate` in place of `r{rate}`.

- `.bin` is vegeta's raw output, and `.txt` is its report.
- `.cpu` is how many CPU cores the server process used, on average.
- `.tachyon` is the profile, and `.flamegraph.html` is a flamegraph made from it.
  Only `--profile` writes these two.

Tachyon can convert a `.tachyon` file to its other formats.
This one is for the Firefox Profiler:
`python -m profiling.sampling replay --gecko -o out.json results/<run>.tachyon`.

`just plot` draws latency, throughput, and server CPU against the target rate,
with one line per framework and server.
It reads only the runs made without `--profile`,
and writes `results/{endpoint}-latency-throughput.png`.

`just hotspots` prints each profiled server's self-time
by package and by frame.
uvloop is written in C,
so on the servers that use it,
the loop's socket I/O appears as `asyncio.Runner.run`.

## The rendering benchmark

`just bench-render` measures `without-html`.
Rendering is a pure function from data to a string,
so this benchmark needs no server, socket, or load generator.
It calls each renderer many times in a loop and takes the best result.

The contenders are:

- `without-html`.
- [htpy](https://htpy.dev/), which works the same way:
  Python calls build an immutable tree, and a walk renders it.
- Jinja, a template engine that compiles templates to Python bytecode.
- Hand-written f-strings with `html.escape`, which build no tree.
  They are the floor:
  the cost of the string work alone, which every other result adds to.

Four workloads cover common shapes of page:

- `table` is a table with many rows.
- `fragment` is a small table, the size an htmx swap returns.
- `page` is a whole document with many attributes.
- `deep` is nested elements,
  where a recursive renderer would use a stack frame per level.
  Jinja has no version of this one.

### Timing rules

- **Output is compared before anything is timed.**
  If the renderers disagree by a single byte, the run fails.
  A renderer that skips escaping or produces different markup
  is doing less work, so its speed can't be compared.
- **The best sample is reported, not the mean.**
  Other work on the machine can only make a sample slower,
  so the fastest of many batches is the closest to the true cost.
  The median's distance above it is printed beside each result,
  which shows when a run was disturbed.
- **The garbage collector stays on.**
  `timeit` turns it off, which suits comparing unrelated snippets.
  Building a tree allocates thousands of objects,
  so here collection is part of the cost.
  `--gc-off` measures without it,
  and the difference between the two is a result in itself.

### Options

- `--workload` runs one workload; repeat it for several.
- `--phases` times building the tree and rendering it separately.
- `--scaling` times the table at several sizes.
- `--profile RENDERER` samples that renderer with Tachyon
  on each selected workload.
  The renderer runs in its own process, so nothing instruments its calls.
  A profiler that did would charge extra
  for every function called once per element.

Each profile prints self-time by package and by frame.
It also leaves a `render-{workload}-{renderer}-prof.tachyon`
and a flamegraph in `results/`, where `just hotspots` finds them.
Garbage collection appears as `gc`,
and code that dataclasses generate appears as `generated code`.

## The other in-process benchmarks

Five more benchmarks follow the [timing rules](#timing-rules) above,
which `benchmarks.timing` implements.
Each checks that its contenders agree before timing them,
and each includes a floor written without any library.
The test suite covers the contenders and the agreement check.

None of the benchmarks runs in CI,
because timings from a shared runner mean little.
Run them on a quiet machine, and check `uptime` first.
`--help` lists each one's options.

### `just bench-asgi`

This measures a framework with no server.
It calls each app directly with a prepared request, inside the app's lifespan,
so only routing, extraction, the handler, and encoding run.

The contenders are the todo application
in without-web, Starlette, Litestar, and FastAPI,
and the floor is a hand-written ASGI callable.
without-web appears twice: once as the `integration` package has it,
and once with only the three routes the others serve
and only the middleware that maps a missing todo to a `404`.
Contenders must agree on each endpoint's status and parsed JSON body.

### `just bench-client`

This measures HTTP clients sending keep-alive GETs to a server
that runs in its own process and sends prepared responses.
The contenders are without-http, httpx, aiohttp, and niquests,
and the floor is raw `asyncio` stream connections.

It reports requests per second and client CPU per request,
with one request in flight and with many,
and bytes per second for a 1 MiB body.
The server's CPU per request is printed beside the client's.
If the two are close, the run measured the server.

### `just bench-streams`

This measures the cost of moving one item through one stage.
Each stage adds one to the item.

- without-streams and aiostream are pull chains,
  as is the floor, a chain of async generators.
- `asyncio.Queue` and anyio memory object streams are push chains,
  with a task per stage.

A second table varies the `buffer` of `tee`.

### `just bench-dag`

This measures the scheduling cost per node,
on graphs of nodes that do nothing: a chain, a wide fan-out, and a lattice.
A second table runs a lattice of nodes that sleep for seeded durations,
and compares the total time with the graph's critical path.

without-dag is compared with tasks that await their dependencies' tasks,
with `graphlib` and `asyncio.wait`,
and with a `gather` per topological level.
The floor awaits each node in sequence.

### `just bench-logs`

This measures one JSON line per logging call, rendered into memory.
The contenders are without-logging, stdlib `logging` with a JSON formatter,
structlog, and loguru, and the floor is a hand-built `json.dumps` line.

without-logging does part of its work after the call returns,
so it is timed until its queue has drained.
A second table times calls below the level threshold.
Contenders must agree on the parsed lines,
apart from the timestamp and the case of the level.

## Building a site: phases, cold and warm

`just bench-site` times a static-site build.
It builds the example blog, `integration.blog`, from a generated corpus.
`--posts` sets how many posts there are,
and `--assets` and `--asset-kb` set the number and size of the images.
The images are random bytes, which compress no better than photos do.

It times each phase of the blog's `site` function separately,
because what you usually want to know is which phase dominates:
parse, build, encode, check, precompress, and write.
The check phase includes making the host's `_headers` and `_redirects` files,
since most of that work is checking them.

Each repetition builds the site twice, cold and then warm.
The cold build starts with the caches on parsing, building,
and compression empty.
The warm build finds them as the cold one left them,
which is what a rebuild in the development server costs.
The best of `--repeat` repetitions is reported for each phase.
The benchmark also reports the process's peak resident memory,
except on Windows, where Python has no `resource` module to read it from.

The corpus is generated so that it can be any size,
and seeded so that two runs time the same work.
Each post has front matter, headings, a code block, a list, a table,
one of the images, and `post:` links to other posts and their headings.
The blog's link check therefore has real cross-references to resolve,
and every file passes its check that something links to it.
