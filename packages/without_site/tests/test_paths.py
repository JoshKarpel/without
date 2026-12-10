from __future__ import annotations

from pathlib import PurePosixPath

import pytest
from without_site import FileFor
from without_site import directory_index
from without_site import html_suffix


@pytest.mark.parametrize(
    ("path", "file"),
    [
        ("/", "index.html"),
        ("/posts/hello/", "posts/hello/index.html"),
        ("/style.css", "style.css"),
        ("/fonts/serif.woff2", "fonts/serif.woff2"),
        ("/CNAME", "CNAME"),
    ],
)
def test_directory_index_gives_each_page_a_directory(path: str, file: str) -> None:
    assert directory_index(path) == PurePosixPath(file)


@pytest.mark.parametrize(
    ("path", "file"),
    [
        ("/", "index.html"),
        ("/posts/hello/", "posts/hello.html"),
        ("/about/", "about.html"),
        ("/style.css", "style.css"),
    ],
)
def test_html_suffix_names_each_page_as_a_file(path: str, file: str) -> None:
    assert html_suffix(path) == PurePosixPath(file)


@pytest.mark.security("a site path cannot name a file outside the directory it is written to")
@pytest.mark.parametrize(
    "path",
    ["posts/", "", "//", "/../etc/passwd", "/posts/../../x", "/./a", "/a//b", "/a\\..\\b", "/a\0b"],
)
@pytest.mark.parametrize("file_for", [directory_index, html_suffix])
def test_a_path_that_could_escape_or_alias_is_refused(path: str, file_for: FileFor) -> None:
    with pytest.raises(ValueError, match="site path"):
        file_for(path)
