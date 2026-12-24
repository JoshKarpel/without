from pathlib import Path

import pytest
from without_watch import CONVENTIONAL
from without_watch import any_of
from without_watch import matching
from without_watch import named
from without_watch import nothing
from without_watch import subdirectories

ROOT = Path("/project")


@pytest.mark.parametrize(
    ("path", "pruned"),
    [
        (ROOT / "build", True),
        (ROOT / "src" / "dist", True),
        (ROOT / "build" / "inside", False),
        (ROOT / "builder", False),
        (ROOT / "Build", False),
    ],
)
def test_named_prunes_an_exact_final_component(path: Path, pruned: bool) -> None:
    assert named("build", "dist")(path, True) is pruned


@pytest.mark.parametrize(
    ("path", "pruned"),
    [
        (ROOT / "module.pyc", True),
        (ROOT / "deep" / "module.pyo", True),
        (ROOT / "module.py", False),
        (ROOT / "MODULE.PYC", False),
        (ROOT / "notes.txt~", True),
    ],
)
def test_matching_prunes_a_final_component_by_pattern_case_sensitively(path: Path, pruned: bool) -> None:
    assert matching("*.py[co]", "*~")(path, False) is pruned


def test_a_prune_is_told_whether_its_path_is_a_directory() -> None:
    def only_directories(path: Path, is_dir: bool) -> bool:
        return is_dir

    combined = any_of(named("never"), only_directories)

    assert (combined(ROOT / "dist", True), combined(ROOT / "dist", False)) == (True, False)


@pytest.mark.parametrize(
    ("path", "pruned"),
    [
        (ROOT / "kept", False),
        (ROOT / "first", True),
        (ROOT / "second.tmp", True),
    ],
)
def test_any_of_prunes_what_any_of_its_prunes_does(path: Path, pruned: bool) -> None:
    assert any_of(named("first"), matching("*.tmp"))(path, False) is pruned


def test_any_of_nothing_prunes_nothing() -> None:
    assert any_of()(ROOT / ".git", True) is False


def test_nothing_prunes_nothing() -> None:
    assert nothing(ROOT / ".git", True) is False


@pytest.mark.parametrize(
    "name",
    [".git", ".venv", "node_modules", "__pycache__", ".ruff_cache", "module.pyc", ".module.py.swp", ".DS_Store"],
)
def test_conventional_prunes_version_control_environments_caches_and_editor_files(name: str) -> None:
    assert CONVENTIONAL(ROOT / name, False) is True


@pytest.mark.parametrize("name", ["src", "module.py", "README.md", "gitignore"])
def test_conventional_keeps_ordinary_sources(name: str) -> None:
    assert CONVENTIONAL(ROOT / name, False) is False


def test_subdirectories_prunes_directories_and_keeps_files() -> None:
    assert subdirectories(ROOT / "src", True)
    assert not subdirectories(ROOT / "src", False)
