# The prune `watch` applies by default beside `CONVENTIONAL`: whatever git ignores under
# each root. Finding the ignore files is ours (git's own layout: `.gitignore` per directory,
# the repository's `info/exclude`, the user's global file); matching their patterns is
# `pathspec`'s, since gitignore's syntax is an external standard.
#
# The files are read once, when the prune is built, so the predicate it returns does no
# I/O and an edit to a `.gitignore` takes effect when the watch restarts.

from __future__ import annotations

import os
from collections.abc import Iterable
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from pathspec import GitIgnoreSpec

from without_watch.changes import Prune


def default_global_ignore(environ: Mapping[str, str], home: Path) -> Path:
    """
    Where git looks for the user's global ignore file when `core.excludesFile` is unset:
    `$XDG_CONFIG_HOME/git/ignore`, else `~/.config/git/ignore`.
    """
    if config := environ.get("XDG_CONFIG_HOME"):
        return Path(config) / "git" / "ignore"
    return home / ".config" / "git" / "ignore"


# Git's default location for this process's user. A global file moved by
# `core.excludesFile` is not found here: that means reading git's configuration and its
# includes, so a user who moved it passes its path to `gitignored` instead.
GIT_DEFAULT_GLOBAL_IGNORE = default_global_ignore(os.environ, Path.home())


@dataclass(frozen=True, slots=True)
class IgnoreFile:
    """One ignore file's patterns, and the directory they are relative to."""

    directory: Path
    spec: GitIgnoreSpec

    @classmethod
    def parse(cls, directory: Path, lines: Iterable[str]) -> IgnoreFile:
        return cls(directory=directory, spec=GitIgnoreSpec.from_lines(lines))

    def verdict(self, path: Path, is_dir: bool) -> bool | None:
        """
        Whether this file ignores `path` (`True`), re-includes it with a `!` pattern
        (`False`), or says nothing about it (`None`). A directory is matched with a
        trailing `/`, so a directory-only pattern (`build/`) matches the directory itself.
        """
        relative = path.relative_to(self.directory).as_posix() + ("/" if is_dir else "")
        return self.spec.check_file(relative).include


@dataclass(frozen=True, slots=True)
class Ignores:
    """
    Every ignore file that applies under one root, in git's order of precedence.

    `base` holds the global file and then `info/exclude`, both relative to the
    repository's top level; `nested` holds each `.gitignore` by its directory, from the top
    level down. A later file's verdict overrides an earlier one's, and a deeper
    `.gitignore` overrides a shallower one, as in git.
    """

    base: tuple[IgnoreFile, ...]
    nested: frozendict[Path, IgnoreFile]

    def ignores(self, path: Path, is_dir: bool) -> bool:
        verdict: bool | None = None
        applying = [*self.base, *(self.nested[d] for d in reversed(path.parents) if d in self.nested)]
        for file in applying:
            if (said := file.verdict(path, is_dir)) is not None:
                verdict = said
        return bool(verdict)


NOTHING_IGNORED = Ignores(base=(), nested=frozendict())


def top_level(start: Path) -> Path | None:
    """The repository holding `start`: the nearest directory at or above it with a `.git`, if any."""
    return next((directory for directory in (start, *start.parents) if (directory / ".git").exists()), None)


def common_git_directory(top: Path) -> Path:
    """
    Where a repository's shared files (`info/exclude` among them) live.

    In a worktree, `.git` is a file naming the worktree's own git directory, and that
    directory's `commondir` names the shared one, relative to itself.
    """
    dot_git = top / ".git"
    if dot_git.is_dir():
        return dot_git
    named = dot_git.read_text(encoding="utf-8").strip().removeprefix("gitdir:").strip()
    git_directory = top / named
    if (common := git_directory / "commondir").is_file():
        return git_directory / common.read_text(encoding="utf-8").strip()
    return git_directory


def read_lines(path: Path) -> list[str] | None:
    """
    The lines of an ignore file, or `None` when there is no file there.

    Git reads the file as bytes, so one that is not UTF-8 is still an ignore file:
    its other bytes decode as `os.fsdecode` decodes a path's, so a pattern still
    matches the name it was written for.
    """
    if not path.is_file():
        return None
    return path.read_text(encoding="utf-8", errors="surrogateescape").splitlines()


def ignores_for(root: Path, global_ignore: Path | None) -> Ignores:
    """
    Read every ignore file that applies under `root`.

    A root git ignores, or one under a directory git ignores, gets `NOTHING_IGNORED`:
    a root the caller names is watched whole, whatever git says. Below a directory root,
    every `.gitignore` git would read is read, which is each one outside an ignored
    directory and outside `.git`.
    """
    is_dir = root.is_dir()
    start = root if is_dir else root.parent
    top = top_level(start)
    scope = start if top is None else top
    base = [
        IgnoreFile.parse(scope, lines)
        for source in (global_ignore, None if top is None else common_git_directory(top) / "info" / "exclude")
        if source is not None and (lines := read_lines(source)) is not None
    ]
    within = [d for d in (*reversed(start.parents), start) if d == scope or scope in d.parents]
    nested = {
        directory: IgnoreFile.parse(directory, lines)
        for directory in within
        if (lines := read_lines(directory / ".gitignore")) is not None
    }
    above = Ignores(base=tuple(base), nested=frozendict(nested))
    between = [d for d in (*reversed(root.parents), root) if scope in d.parents]
    if any(above.ignores(d, d.is_dir()) for d in between):
        return NOTHING_IGNORED
    if not is_dir:
        return above
    return Ignores(base=above.base, nested=frozendict(nested | below(root, above)))


def below(root: Path, above: Ignores) -> dict[Path, IgnoreFile]:
    """Each `.gitignore` under `root` that git reads, given the ignore files that apply above it."""
    found: dict[Path, IgnoreFile] = {}
    for directory, subdirectories, _ in os.walk(root):
        here = Path(directory)
        if here != root and (lines := read_lines(here / ".gitignore")) is not None:
            found[here] = IgnoreFile.parse(here, lines)
        current = Ignores(base=above.base, nested=frozendict(above.nested | found))
        # Pruned in place, which is how `os.walk` is told not to descend.
        subdirectories[:] = [
            name for name in subdirectories if name != ".git" and not current.ignores(here / name, is_dir=True)
        ]
    return found


def gitignored(*roots: Path, global_ignore: Path | None = GIT_DEFAULT_GLOBAL_IGNORE) -> Prune:
    """
    Prune what git ignores under `roots`, by the ignore files that apply to each.

    That is the `.gitignore` in each root and in each directory below it git reads, those
    in its ancestors up to the repository's top level (the nearest directory above holding
    a `.git`, a worktree's `.git` file included), the repository's `info/exclude`, and
    `global_ignore`, git's default location unless given (`None` for none). Each file's
    patterns are relative to its own directory, and the global file's and `info/exclude`'s
    to the top level; a root no repository holds reads only the global file, relative to
    the root. Patterns match case-sensitively on every platform.

    The files are read here, once, so the returned predicate does no I/O, and an edit to
    one takes effect when the prune is built again. A root git ignores, or one under an
    ignored directory, is skipped rather than pruned whole, and a root itself is never
    pruned.
    """
    ignores = {root.absolute(): ignores_for(root.absolute(), global_ignore) for root in roots}

    def prune(path: Path, is_dir: bool) -> bool:
        containing = [root for root in ignores if root in path.parents]
        if not containing:
            return False
        deepest = max(containing, key=lambda root: len(root.parts))
        return ignores[deepest].ignores(path, is_dir)

    return prune
