# CLAUDE.md

## Start here

Before doing anything else, read [`PHILOSOPHY.md`](PHILOSOPHY.md).
It is the standard I measure new work against,
so use it to frame a design decision.
It rests on one idea: thin layers with narrow interfaces,
where every boundary between two layers is a value you can hold.

Three things about it are easy to get wrong:

- The stateful stream processor is the _vocabulary_ the layers share,
  and not the point.
  `without-html` uses none of it, and `without-async` sits below it.
- The craft principles (values over places, parse don't validate,
  functional core and imperative shell) are tools that serve the layering.
- It is ahead of the code in places, and says where.
  For what the code does today, trust the package's guide.

Then read the guide for each package you are touching.
A package's docs are all in `docs/<package>/`:

- `index.md` is the guide, and carries the design narrative.
- Other pages there go deeper on one subject.
  The `nav` in [`mkdocs.yml`](mkdocs.yml) lists every page.
- `reference.md` is generated from the docstrings by
  [`docs/hooks.py`](docs/hooks.py), so you won't find it on disk.

Each package's `README.md` is a short orientation that links to its guide.
`packages/integration` holds example applications that use several packages together.

Preview the documentation site with `just docs`,
and check it with `just docs-build`, which fails on a broken link.

## Before you change how the repo works

- [`docs/contributing/workspace-layout.md`](docs/contributing/workspace-layout.md):
  adding a package, where a `conftest.py` can go,
  and why package directories have underscores and an `__init__.py`.
- [`docs/contributing/releasing.md`](docs/contributing/releasing.md):
  how the packages are versioned, pinned to each other, and published.
- [`docs/contributing/mutation-testing.md`](docs/contributing/mutation-testing.md),
  with the `mutation-testing` skill:
  running `just mutate`, and telling a hole in the tests
  from a mutant that no test can kill.
