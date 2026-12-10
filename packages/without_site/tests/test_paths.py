from __future__ import annotations

from pathlib import PurePosixPath

import pytest
from without_site import DIRECTORY_INDEX
from without_site import HTML_SUFFIX
from without_site import Layout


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
    assert DIRECTORY_INDEX.file_for(path) == PurePosixPath(file)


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
    assert HTML_SUFFIX.file_for(path) == PurePosixPath(file)


@pytest.mark.security("a site path cannot name a file outside the directory it is written to")
@pytest.mark.parametrize(
    "path",
    ["posts/", "", "//", "/../etc/passwd", "/posts/../../x", "/./a", "/a//b", "/a\\..\\b", "/a\0b"],
)
@pytest.mark.parametrize("layout", [DIRECTORY_INDEX, HTML_SUFFIX], ids=["directory index", "html suffix"])
def test_a_path_that_could_escape_or_alias_is_refused(path: str, layout: Layout) -> None:
    with pytest.raises(ValueError, match="site path"):
        layout.file_for(path)


@pytest.mark.parametrize(
    ("layout", "path", "url"),
    [
        (DIRECTORY_INDEX, "/posts/hello/", "/posts/hello/"),
        (DIRECTORY_INDEX, "/style.css", "/style.css"),
        (HTML_SUFFIX, "/", "/"),
        (HTML_SUFFIX, "/posts/hello/", "/posts/hello"),
        (HTML_SUFFIX, "/style.css", "/style.css"),
    ],
)
def test_each_layout_serves_a_page_at_the_url_its_host_does(layout: Layout, path: str, url: str) -> None:
    assert layout.url_for(path) == url
