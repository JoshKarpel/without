from __future__ import annotations

from pathlib import Path

import pytest
from benchmarks.site.corpus import corpus_posts
from benchmarks.site.corpus import write_corpus
from integration.blog import site


def test_the_corpus_is_the_same_for_the_same_seed_and_differs_for_another() -> None:
    assert corpus_posts(5, seed=1) == corpus_posts(5, seed=1)
    assert corpus_posts(5, seed=1) != corpus_posts(5, seed=2)


def test_a_corpus_with_more_photos_than_posts_to_show_them_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match=r"^3 photos need at least as many posts to show them, not 2$"):
        write_corpus(tmp_path / "content", posts=2, asset_files=3, asset_bytes=10, seed=0)

    assert not (tmp_path / "content").exists()


def test_a_written_corpus_builds_with_every_link_resolving(tmp_path: Path) -> None:
    write_corpus(tmp_path / "content", posts=30, asset_files=2, asset_bytes=1000, seed=3)

    files = site(tmp_path / "content", "https://blog.example", per_page=7)

    assert sum(1 for path in files if path.startswith("/posts/") and path.endswith("/")) == 30
    assert [path for path in files if path.startswith("/page/") and path.endswith("/")] == [
        "/page/2/",
        "/page/3/",
        "/page/4/",
        "/page/5/",
    ]
    assert (
        files["/photos/photo-0001.jpg"] == (tmp_path / "content" / "static" / "photos" / "photo-0001.jpg").read_bytes()
    )
    assert len(files["/photos/photo-0001.jpg"]) == 1000
