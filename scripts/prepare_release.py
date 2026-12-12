# /// script
# requires-python = ">=3.15"
# dependencies = ["packaging==26.3"]
#
# [tool.uv]
# exclude-newer = "7 days"
# ///
"""
Stamp the shared release version and pin intra-workspace dependencies.

The workspace publishes every `without*` member at one lockstep version (issue
#18). A built distribution strips `[tool.uv.sources]`, so a sibling dependency
declared as a bare name would ship with no version bound and could resolve
against an incompatible release. Run this against a release checkout before
building: it rewrites each publishable member's own version and pins its
sibling dependencies to `== <version>`, so every wheel pins exactly the
siblings it was built against.

The edits are deliberately not committed; they exist only in the publish
workflow's ephemeral checkout.
"""

from __future__ import annotations

import json
import sys
import tomllib
from pathlib import Path

from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet

PACKAGES_DIR = Path(__file__).resolve().parent.parent / "packages"


def pinned(requirement: Requirement, version: str) -> str:
    """
    `requirement` pinned to `== version`, as a TOML string, keeping its extras and its
    environment marker: `without-site[dev]` pins to `without-site[dev]==1.2.0`, which
    still installs the extra's dependencies.

    `packaging` writes a marker's strings in double quotes, so the result is escaped as
    a JSON string, whose escapes are all valid in a TOML basic string.
    """
    exact = Requirement(str(requirement))
    exact.specifier = SpecifierSet(f"=={version}")
    return json.dumps(str(exact))


def replace_once(text: str, old: str, new: str, *, path: Path, what: str) -> str:
    """
    Like `text.replace(old, new)`, but raise if `old` was not present.

    A silent no-op replace here would defeat the release safety goal: a wheel
    could publish with an unstamped version or an unpinned sibling. Failing
    loud on the missing substring (usually pyproject formatting drift) surfaces
    the problem before anything is built.
    """
    if old not in text:
        raise ValueError(f"{path}: expected to {what} but found no '{old}' to replace")
    return text.replace(old, new)


def stamp_and_pin(pyproject_text: str, version: str, siblings: frozenset[str], path: Path) -> str:
    """
    Set the member's own version to `version` and pin each sibling dependency to it.

    Only dependencies naming a `sibling` are rewritten, in `dependencies` and in
    every extra under `optional-dependencies`; third-party requirements are left
    untouched. Editing the raw text (rather than re-serializing the
    parsed document) keeps formatting and comments stable.

    Raises `ValueError` naming `path` if any expected substitution finds no
    target to replace, so formatting drift cannot silently produce an unpinned
    build.
    """
    document = tomllib.loads(pyproject_text)
    project = document["project"]
    stamped = replace_once(
        pyproject_text,
        f'version = "{project["version"]}"',
        f'version = "{version}"',
        path=path,
        what=f"stamp version {version}",
    )
    # An extra's siblings ship unpinned as surely as a required one's would. A
    # requirement in both lists is one string in the text, so each is pinned once.
    extras = project.get("optional-dependencies", {}).values()
    requirements = dict.fromkeys([*project.get("dependencies", []), *(each for extra in extras for each in extra)])
    for requirement in requirements:
        parsed = Requirement(requirement)
        if parsed.name in siblings:
            stamped = replace_once(
                stamped,
                f'"{requirement}"',
                pinned(parsed, version),
                path=path,
                what=f"pin sibling {parsed.name}",
            )
    return stamped


def publishable_pyprojects(packages_dir: Path) -> list[Path]:
    """Each publishable member's `pyproject.toml`: the `without*` family the publish glob selects."""
    return sorted(packages_dir.glob("without*/pyproject.toml"))


def main(version: str, packages_dir: Path) -> None:
    names = {
        path: str(tomllib.loads(path.read_text(encoding="utf-8"))["project"]["name"])
        for path in publishable_pyprojects(packages_dir)
    }
    siblings = frozenset(names.values())
    for path, name in names.items():
        path.write_text(stamp_and_pin(path.read_text(encoding="utf-8"), version, siblings, path), encoding="utf-8")
        print(f"pinned {name} -> {version}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(f"usage: {Path(sys.argv[0]).name} <version>")
    main(sys.argv[1], PACKAGES_DIR)
