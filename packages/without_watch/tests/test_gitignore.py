# `gitignored` against ignore files laid out the way git lays them out. Every test passes
# `global_ignore` itself, so the user's own global ignore file never reaches it, and none
# needs git: a repository's top level is wherever a `.git` is.

from pathlib import Path

import pytest
from without_watch import gitignored
from without_watch.gitignore import default_global_ignore


def repository(top: Path) -> Path:
    """A repository's top level at `top`: a `.git` directory with an empty `info/exclude`."""
    (top / ".git" / "info").mkdir(parents=True)
    (top / ".git" / "info" / "exclude").write_text("")
    return top


def ignoring(directory: Path, *patterns: str) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / ".gitignore").write_text("\n".join(patterns) + "\n")


def test_a_pattern_in_the_roots_gitignore_prunes_what_it_matches(tmp_path: Path) -> None:
    ignoring(repository(tmp_path), "*.log")

    prune = gitignored(tmp_path, global_ignore=None)

    assert (prune(tmp_path / "build.log", False), prune(tmp_path / "build.txt", False)) == (True, False)


def test_a_gitignore_that_is_not_utf8_still_prunes_what_it_matches(tmp_path: Path) -> None:
    # Latin-1 `café.log`, whose `é` is no UTF-8 byte sequence.
    (repository(tmp_path) / ".gitignore").write_bytes(b"caf\xe9.log\n*.tmp\n")

    prune = gitignored(tmp_path, global_ignore=None)

    assert (prune(tmp_path / "scratch.tmp", False), prune(tmp_path / "scratch.txt", False)) == (True, False)


def test_a_directory_only_pattern_prunes_the_directory_itself(tmp_path: Path) -> None:
    ignoring(repository(tmp_path), "dist/")

    prune = gitignored(tmp_path, global_ignore=None)

    assert (prune(tmp_path / "dist", True), prune(tmp_path / "dist", False)) == (True, False)


def test_a_negated_pattern_re_includes_what_an_earlier_one_ignored(tmp_path: Path) -> None:
    ignoring(repository(tmp_path), "*.log", "!keep.log")

    assert not gitignored(tmp_path, global_ignore=None)(tmp_path / "keep.log", False)


def test_a_nested_gitignore_is_relative_to_its_own_directory(tmp_path: Path) -> None:
    repository(tmp_path)
    ignoring(tmp_path / "sub", "/anchored")

    prune = gitignored(tmp_path, global_ignore=None)

    assert (prune(tmp_path / "sub" / "anchored", False), prune(tmp_path / "anchored", False)) == (True, False)


def test_a_deeper_gitignore_overrides_a_shallower_one(tmp_path: Path) -> None:
    ignoring(repository(tmp_path), "*.log")
    ignoring(tmp_path / "sub", "!*.log")

    prune = gitignored(tmp_path, global_ignore=None)

    assert (prune(tmp_path / "sub" / "kept.log", False), prune(tmp_path / "dropped.log", False)) == (False, True)


def test_a_gitignore_inside_an_ignored_directory_is_not_read(tmp_path: Path) -> None:
    ignoring(repository(tmp_path), "build/")
    ignoring(tmp_path / "build", "!*")

    assert gitignored(tmp_path, global_ignore=None)(tmp_path / "build" / "out.o", False)


def test_a_gitignore_above_the_root_applies_within_the_repository(tmp_path: Path) -> None:
    ignoring(repository(tmp_path), "*.log")
    (tmp_path / "packages").mkdir()

    assert gitignored(tmp_path / "packages", global_ignore=None)(tmp_path / "packages" / "a.log", False)


def test_a_gitignore_above_the_repository_does_not_apply(tmp_path: Path) -> None:
    ignoring(tmp_path, "*.log")
    repository(tmp_path / "repo")

    assert not gitignored(tmp_path / "repo", global_ignore=None)(tmp_path / "repo" / "a.log", False)


def test_the_repositorys_info_exclude_applies_relative_to_its_top_level(tmp_path: Path) -> None:
    (repository(tmp_path) / ".git" / "info" / "exclude").write_text("/scratch\n")
    (tmp_path / "packages").mkdir()

    prune = gitignored(tmp_path / "packages", global_ignore=None)

    assert (prune(tmp_path / "packages" / "scratch", True), prune(tmp_path / "scratch", True)) == (False, False)
    assert gitignored(tmp_path, global_ignore=None)(tmp_path / "scratch", True)


def test_a_worktrees_exclude_file_is_the_common_git_directorys(tmp_path: Path) -> None:
    common = repository(tmp_path / "main") / ".git"
    (common / "info" / "exclude").write_text("excluded.txt\n")
    (common / "worktrees" / "feature").mkdir(parents=True)
    (common / "worktrees" / "feature" / "commondir").write_text("../..\n")
    worktree = tmp_path / "feature"
    worktree.mkdir()
    (worktree / ".git").write_text(f"gitdir: {common / 'worktrees' / 'feature'}\n")

    assert gitignored(worktree, global_ignore=None)(worktree / "excluded.txt", False)


def test_a_git_directory_with_no_commondir_holds_its_own_exclude_file(tmp_path: Path) -> None:
    separate = tmp_path / "separate.git"
    (separate / "info").mkdir(parents=True)
    (separate / "info" / "exclude").write_text("excluded.txt\n")
    (tmp_path / "work").mkdir()
    (tmp_path / "work" / ".git").write_text("gitdir: ../separate.git\n")

    assert gitignored(tmp_path / "work", global_ignore=None)(tmp_path / "work" / "excluded.txt", False)


def test_the_global_ignore_file_applies_relative_to_the_top_level(tmp_path: Path) -> None:
    global_ignore = tmp_path / "global-ignore"
    global_ignore.write_text("/top-only\n*.swp\n")
    repository(tmp_path / "repo")
    (tmp_path / "repo" / "inner").mkdir()

    prune = gitignored(tmp_path / "repo" / "inner", global_ignore=global_ignore)

    assert (
        prune(tmp_path / "repo" / "inner" / "x.swp", False),
        prune(tmp_path / "repo" / "inner" / "top-only", False),
    ) == (
        True,
        False,
    )


def test_a_root_no_repository_holds_reads_only_the_global_ignore_file(tmp_path: Path) -> None:
    global_ignore = tmp_path / "global-ignore"
    global_ignore.write_text("/top-only\n")
    ignoring(tmp_path / "mount", "*.yaml")

    prune = gitignored(tmp_path / "mount", global_ignore=global_ignore)

    assert (prune(tmp_path / "mount" / "top-only", False), prune(tmp_path / "mount" / "a.yaml", False)) == (True, True)


def test_a_missing_global_ignore_file_is_no_patterns(tmp_path: Path) -> None:
    repository(tmp_path)

    assert not gitignored(tmp_path, global_ignore=tmp_path / "absent")(tmp_path / "anything", False)


@pytest.mark.parametrize("ignored_part", ["dist", "dist/deep"])
def test_a_root_git_ignores_is_watched_whole(tmp_path: Path, ignored_part: str) -> None:
    ignoring(repository(tmp_path), "dist/", "*.log")
    root = tmp_path / ignored_part
    root.mkdir(parents=True)

    assert not gitignored(root, global_ignore=None)(root / "a.log", False)


def test_a_file_root_is_watched_through_its_directorys_ignore_files(tmp_path: Path) -> None:
    ignoring(repository(tmp_path), "*.map")
    (tmp_path / "style.css").write_text("body {}")

    prune = gitignored(tmp_path / "style.css", global_ignore=None)

    assert (prune(tmp_path / "style.css", False), prune(tmp_path / "style.css.map", False)) == (False, False)


def test_a_path_outside_every_root_is_not_pruned(tmp_path: Path) -> None:
    ignoring(repository(tmp_path), "*.log")
    (tmp_path / "a").mkdir()

    assert not gitignored(tmp_path / "a", global_ignore=None)(tmp_path / "b" / "c.log", False)


def test_a_path_is_judged_by_the_deepest_root_holding_it(tmp_path: Path) -> None:
    ignoring(repository(tmp_path), "dist/", "*.log")
    (tmp_path / "dist").mkdir()

    prune = gitignored(tmp_path, tmp_path / "dist", global_ignore=None)

    assert (prune(tmp_path / "dist" / "a.log", False), prune(tmp_path / "a.log", False)) == (False, True)


def test_the_global_ignore_file_is_under_xdg_config_home_when_it_is_set() -> None:

    assert default_global_ignore({"XDG_CONFIG_HOME": "/config"}, Path("/home/someone")) == Path("/config/git/ignore")


@pytest.mark.parametrize("environ", [{}, {"XDG_CONFIG_HOME": ""}])
def test_the_global_ignore_file_is_under_the_home_directory_otherwise(environ: dict[str, str]) -> None:

    assert default_global_ignore(environ, Path("/home/someone")) == Path("/home/someone/.config/git/ignore")
