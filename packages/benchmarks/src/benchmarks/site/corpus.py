"""
A generated blog for the static-site benchmark: as many posts as asked for, shaped like
the example blog's, and a directory of binary assets beside them.

The posts are generated rather than copied so the corpus can be any size, and seeded so
two runs time the same work. Each post exercises what a real one does: front matter,
headings with anchors, `post:` links to other posts and their headings, code, a list,
and a table. The assets are random bytes, which compress no better than a photo does,
so they cost what copying real images costs and nothing more.
"""

from __future__ import annotations

import random
import shutil
from collections.abc import Mapping
from datetime import date
from datetime import timedelta
from pathlib import Path

from integration.blog import CONTENT

TAGS = ("design", "html", "markdown", "python", "release", "testing", "notes", "performance")
WORDS = [
    "a",
    "tree",
    "is",
    "built",
    "once",
    "and",
    "rendered",
    "once",
    "at",
    "the",
    "end",
    "of",
    "the",
    "build",
    "every",
    "link",
    "resolves",
    "before",
    "the",
    "site",
    "is",
    "written",
    "to",
    "its",
    "directory",
    "the",
    "script",
    "holds",
    "the",
    "continuation",
    "and",
    "calls",
    "each",
    "phase",
    "in",
    "order",
    "markdown",
    "becomes",
    "elements",
    "where",
    "it",
    "is",
    "parsed",
    "and",
    "nowhere",
    "later",
]
FIRST_DAY = date(2020, 1, 1)


def slug(number: int) -> str:
    """The slug of post `number`, which `post:` links in other posts name."""
    return f"post-{number:05d}"


def sentence(chooser: random.Random, words: int) -> str:
    """A sentence of `words` words, capitalized and ended."""
    text = " ".join(chooser.choice(WORDS) for _ in range(words))
    return f"{text[0].upper()}{text[1:]}."


def paragraph(chooser: random.Random) -> str:
    """A few sentences, one per line, as the posts' authors write them."""
    return "\n".join(sentence(chooser, chooser.randint(8, 20)) for _ in range(chooser.randint(2, 5)))


def post_source(number: int, count: int, chooser: random.Random) -> str:
    """
    The markdown of post `number` of `count`, linking only to posts that exist.

    Every post has the headings `## Background` and `## Details`, so a link to another
    post's `#details` always has a target, and the link check does real work on it.
    """
    # A Python list of strings is a TOML array of literal strings, so `!r` writes it.
    tags = sorted(chooser.sample(TAGS, chooser.randint(1, 3)))
    published = FIRST_DAY + timedelta(days=number)
    other = slug(chooser.randrange(count))
    nearby = slug(chooser.randrange(count))
    rows = "\n".join(f"| {chooser.choice(WORDS)} | {chooser.randint(1, 999)} |" for _ in range(chooser.randint(2, 6)))
    items = "\n".join(f"- {sentence(chooser, chooser.randint(3, 8))}" for _ in range(chooser.randint(2, 5)))
    return f"""---
title = "{sentence(chooser, chooser.randint(3, 7))[:-1]}"
published = {published.isoformat()}
tags = {tags!r}
---

{paragraph(chooser)}

## Background

{paragraph(chooser)}
See [an earlier note](post:{other}) and [its details](post:{nearby}#details).

{items}

## Details

{paragraph(chooser)}

```python
def step_{number}(value: int) -> int:
    return value * {chooser.randint(2, 9)}
```

| word | count |
|------|-------|
{rows}

{paragraph(chooser)}
"""


def corpus_posts(count: int, seed: int) -> Mapping[str, str]:
    """Each generated post's file name and markdown, the same for the same `count` and `seed`."""
    chooser = random.Random(seed)
    return {f"{slug(number)}.md": post_source(number, count, chooser) for number in range(count)}


def write_corpus(directory: Path, *, posts: int, asset_files: int, asset_bytes: int, seed: int) -> None:
    """
    Write a blog's sources into `directory`, which must not exist yet: `posts` posts, the
    example blog's stylesheet and static files, and `asset_files` binary images of
    `asset_bytes` each under `static/photos/`.
    """
    shutil.copytree(CONTENT, directory, ignore=shutil.ignore_patterns("posts"))
    (directory / "posts").mkdir()
    for name, source in corpus_posts(posts, seed).items():
        (directory / "posts" / name).write_text(source)
    photos = directory / "static" / "photos"
    photos.mkdir()
    chooser = random.Random(seed)
    for number in range(asset_files):
        (photos / f"photo-{number:04d}.jpg").write_bytes(chooser.randbytes(asset_bytes))
