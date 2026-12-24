# The prunes the watcher ships, built by composing predicates rather than by
# configuring one. Pruning decides what is never watched, listed, or reported; which
# changes a consumer cares about (only `*.py`, say) is a filter on the batches instead.

from __future__ import annotations

from fnmatch import fnmatchcase
from pathlib import Path

from without_watch.changes import Prune


def named(*names: str) -> Prune:
    """Prune a path whose final component is exactly one of `names`."""
    wanted = frozenset(names)

    def prune(path: Path, is_dir: bool) -> bool:
        return path.name in wanted

    return prune


def matching(*patterns: str) -> Prune:
    """Prune a path whose final component matches one of the `fnmatch` `patterns`, case-sensitively."""

    def prune(path: Path, is_dir: bool) -> bool:
        return any(fnmatchcase(path.name, pattern) for pattern in patterns)

    return prune


def any_of(*prunes: Prune) -> Prune:
    """Prune a path any of `prunes` prunes."""

    def prune(path: Path, is_dir: bool) -> bool:
        return any(one(path, is_dir) for one in prunes)

    return prune


def nothing(path: Path, is_dir: bool) -> bool:
    """Prune nothing: the predicate for watching every path."""
    return False


def subdirectories(path: Path, is_dir: bool) -> bool:
    """
    Prune every directory, so a watch reads only what is directly in its roots.

    A root is never pruned, so `watch(root, prune=subdirectories)` watches one directory
    without walking what is under it, which suits a file followed through its parent.
    """
    return is_dir


# Version-control and virtual-environment directories, tool caches, and editor temporary
# files, after watchfiles' `DefaultFilter` list with `.ruff_cache` added.
CONVENTIONAL = any_of(
    named(".git", ".hg", ".svn", ".venv", ".tox", "node_modules", "__pycache__", ".idea"),
    named(".mypy_cache", ".pytest_cache", ".ruff_cache", ".hypothesis"),
    matching("*.py[cod]", ".*.sw?", "*~", ".#*", ".DS_Store", "flycheck_*", "*.___jb_???___"),
)
