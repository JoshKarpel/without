# Releasing

How the packages in this workspace are versioned and published,
how to make a release, and how to set up a new package on PyPI.
The release itself runs in
[`publish.yml`](https://github.com/JoshKarpel/without/blob/1322eff96ae575c02ba0f057bba4edc4e7b0674d/.github/workflows/publish.yml),
which calls
[`prepare_release.py`](https://github.com/JoshKarpel/without/blob/1322eff96ae575c02ba0f057bba4edc4e7b0674d/scripts/prepare_release.py).

## Versioning: lockstep

Every `without*` package ships at one shared version, taken from the release tag.
Each one depends on its siblings at exactly that version.

The packages are tightly coupled, because most of them are written
against the same few interfaces.
One version is simpler to reason about than a separate version per package,
and it matches the single [changelog](../changelog.md).
The cost is that a package with no changes still gets a new version
on every release.
That is cheaper than maintaining version bounds between the packages.

## Distribution names

The workflow publishes exactly the `packages/without*` directories.
`publish.yml` and `prepare_release.py` both use that glob,
so no list of packages has to be maintained.

- A package's distribution name matches its import name,
  apart from `-` and `_`.
  No package needs a `module-name` override for the build backend.
- No distribution is named `without`.
  That is the name of the project.
- `integration` and `benchmarks` are never published.
  The glob doesn't select them,
  and their `Private :: Do Not Upload` classifier makes PyPI reject an upload.

## Intra-workspace dependencies are pinned at build

In the workspace, a package names its sibling without a version,
as in `without-streams`, and `[tool.uv.sources]` points at the local copy.
A built wheel doesn't contain `[tool.uv.sources]`.
If nothing changed the dependency,
the wheel would accept any version of its sibling,
including an incompatible one.

So before the workflow builds anything, `prepare_release.py` edits
each package's `pyproject.toml`.
It sets the package's own version,
and pins every sibling dependency to `== <version>`.
This covers siblings that an extra adds, such as `without-http`
in `without-site[dev]`.
A pin keeps any extra or environment marker that the requirement has.

These edits exist only in the workflow's checkout, and are never committed.
The development workspace keeps using the local copies.

## The release process

1. In [`CHANGELOG.md`](../changelog.md),
   move the `## Unreleased` section under a new `## <version>` heading,
   and commit it.
2. Create a GitHub Release with the tag `v<version>`, such as `v0.1.0`.

Publishing the release starts `publish.yml`.
It derives the version from the tag, runs `prepare_release.py`,
builds every `without*` package, and uploads them with `uv publish`.
The workflow authenticates to PyPI over OIDC, so no API token is stored.

## Trusted publishing setup (one-time, per project)

PyPI's [trusted publishing](https://docs.pypi.org/trusted-publishers/)
lets a workflow upload to a project that trusts it.
One workflow can publish many projects.
On PyPI, add the same trusted publisher to each `without*` project:

- Owner: `JoshKarpel`
- Repository: `without`
- Workflow filename: `publish.yml`
- Environment: `pypi`

When the workflow runs, PyPI issues one short-lived token
that covers every project with a matching publisher.
A single `uv publish` therefore uploads the whole family.

Two limits apply:

- The workflow that a trusted publisher names can't be a reusable workflow.
- PyPI has no publisher for a whole organization,
  so each project needs its own registration.

### First-time bootstrap

You can only attach a trusted publisher to a project that exists.
PyPI does have pending publishers, for projects that don't exist yet.
Each one must be unique on its owner, repository, workflow, and environment,
though, and all of our packages share those four values
([warehouse#16920](https://github.com/pypi/warehouse/issues/16920)).

So create each project first, by uploading an empty `0.0.0` release:

1. Create a short-lived, account-scoped PyPI API token
   (Account settings → API tokens), and export it:

   ```bash
   export UV_PUBLISH_TOKEN=pypi-...
   ```

2. Name the packages to create.
   The recipe asks for confirmation first, because it uploads to the real index.

   ```bash
   just bootstrap-pypi without-streams without-asgi
   ```

   PyPI limits you to a few new projects a day,
   so a large set takes several days.
   The script skips a project that already exists, so you can safely rerun it.

   To rehearse, call the script directly:
   `uv run --script scripts/bootstrap_pypi.py --test <names...>`
   uploads to TestPyPI, and `--dry-run` only builds.

3. On each new project, add the trusted publisher described above.
4. Delete the account-scoped token.

The first real release supersedes the `0.0.0` placeholder.

To add a package later, follow the same steps with that one name.
