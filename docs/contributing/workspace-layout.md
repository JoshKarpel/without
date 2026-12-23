# Workspace Layout

Why each package directory is named with underscores
and contains an `__init__.py`, and what a new package has to add.
[Releasing](releasing.md) covers how the packages are versioned and published.

## Every package keeps its tests in a directory called `tests`

pytest and mypy each check the whole workspace in one pass,
and both derive a file's module name from its path.
If the package directory isn't part of that name,
every `tests/conftest.py` competes for the same one:

```text
_pytest.pathlib.ImportPathMismatchError: ('tests.conftest', ...)
mypy: Duplicate module named "tests"
```

Both tools stop climbing at a directory
whose name isn't a valid Python identifier.
A directory called `packages/without-html` could therefore never be part
of a module name:

```text
mypy: without-html contains __init__.py but is not a valid Python package name
```

So the directory is `packages/without_html`,
and `packages/`, each package, and every tests directory
contain an `__init__.py`.
A test module's name is then `packages.without_html.tests.test_render`,
which is unique across the workspace.
A `conftest.py` also works at any depth:

- `packages/conftest.py` holds the fixtures every package shares.
- `packages/<package>/tests/conftest.py` holds one package's fixtures.
- A `conftest.py` in a subdirectory of `tests` holds anything narrower.

None of this reaches users.
A package's distribution name comes from its `pyproject.toml`,
so PyPI still has `without-html`.
The `__init__.py` files sit beside `pyproject.toml` and outside `src/`,
so no wheel contains one.

Don't remove `packages/__init__.py`, even though it is empty.
Without it, a package's tests are named `without_html.tests.*`,
which shadows the real `without_html`.
mypy then reports a missing attribute on the package,
which doesn't point at the cause.

## Source keeps its own names

Source files need the opposite treatment.
`render.py` has to be `without_html.render`,
and not `packages.without_html.src.without_html.render`.

mypy's `explicit_package_bases` setting names each file relative
to the longest matching entry in `mypy_path`.
The repository root is the entry for the tests,
and each package's `src` is the entry for its source.
If a `src` entry is missing,
mypy finds each source file under both names and stops.

`mypy_path` doesn't take globs.
[`scripts/package_bases.py`](https://github.com/JoshKarpel/without/blob/1322eff96ae575c02ba0f057bba4edc4e7b0674d/scripts/package_bases.py)
generates the entries into a `cog` block in `pyproject.toml`,
and a pre-commit hook reruns it.

## Adding a package

- Name the directory for the import package:
  `packages/without_thing` for `without-thing`.
- Add an empty `__init__.py` to `packages/without_thing`,
  to `packages/without_thing/tests`,
  and to any subdirectory of `tests`.
- Run `pre-commit` (or `uv run cog -r -I scripts pyproject.toml`)
  to add the package's `src` to `mypy_path`.
  If you skip this, the next type check fails with
  `Source file found twice under different module names`.
- Write the guide at `docs/without-thing/index.md`,
  and add it to the `nav` in `mkdocs.yml`
  beside `without-thing/reference.md`.
  The docs build generates the reference page, but not the `nav` entry.
- [Create the project on PyPI](releasing.md#first-time-bootstrap)
  before the first release that includes it.

## Shared test code

Put a fixture that several test modules use
in the package's `tests/conftest.py`.
pytest finds it there with no import.

Put anything else they share in a `tests/helpers.py`:
a sample value, a test double, or a small driver that runs one exchange.
Test modules then never import each other.
If one imported `test_client` to reach its `echo_app`,
collecting one file would depend on another,
and a reader couldn't tell which of two same-named helpers was in use.

Import the module relatively, with `from .helpers import ...`.
An absolute `from helpers import ...` fails,
because the tests directory is a package and isn't on `sys.path`.

Ruff rejects relative imports from a _parent_ package (`TID252`).
A test in a subdirectory names helpers one level up in full:
`from packages.integration.tests.helpers import running`.
