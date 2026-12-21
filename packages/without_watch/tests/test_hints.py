from pathlib import Path

from without_watch import Rescan
from without_watch.hints import covering
from without_watch.hints import recursive_watches


def test_a_path_inside_a_root_is_covered_by_its_own_rescan() -> None:

    assert covering(Path("/root/inner"), (Path("/root"),)) == (Rescan(Path("/root/inner")),)


def test_a_path_above_roots_is_covered_by_rescans_of_the_roots_under_it() -> None:
    roots = (Path("/site/style.css"), Path("/site/content"), Path("/elsewhere"))

    assert covering(Path("/site"), roots) == (Rescan(Path("/site/style.css")), Rescan(Path("/site/content")))


def test_a_path_unrelated_to_every_root_is_covered_by_nothing() -> None:

    assert covering(Path("/elsewhere"), (Path("/root"),)) == ()


def test_a_recursive_backend_watches_each_directory_root_and_each_file_roots_directory() -> None:
    roots = (Path("/project/content"), Path("/site/style.css"))
    desired = frozenset({Path("/project/content"), Path("/project/content/posts"), Path("/site")})

    assert recursive_watches(desired, roots) == (Path("/project/content"), Path("/site"))


def test_a_recursive_backend_leaves_out_a_directory_under_another_it_watches() -> None:
    roots = (Path("/project"), Path("/project/content"), Path("/project/style.css"))
    desired = frozenset({Path("/project"), Path("/project/content")})

    assert recursive_watches(desired, roots) == (Path("/project"),)
