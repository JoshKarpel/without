from __future__ import annotations

import pytest
from without_html import render
from without_markdown import RAW_HTML
from without_markdown import RENDERERS
from without_markdown import converter
from without_markdown import gfm

from .helpers import html_events

# One document per thing the default parser can produce, each compared against
# markdown-it's own HTML renderer. The defaults mean to build the tree markdown-it would
# write, so a site that switches converters changes nothing it did not ask to change; the
# one place they depart on purpose (inline code in an image's `alt`) has its own test.
DOCUMENTS = {
    "headings": "# One\n\n## Two *em*\n\nThree\n=====\n\n###### Six",
    "inline": 'Some *em*, **strong**, ~~gone~~, ~single~, `code`, and a [link](/to "title").',
    "autolinks": "<https://example.com>, www.example.com, https://example.org/a?b=c, and a@example.com.",
    "breaks": "soft\nbreak, hard  \nbreak, and backslash\\\nbreak",
    "entities": '&copy; &amp; &#35; \\*not em\\* and <, >, "quotes"',
    "images": '![alt *with* emphasis](/i.png "title") and ![](/empty.png)',
    "reference links": "[one][1] and [two]\n\n[1]: /one\n[two]: /two 'Two'",
    "tight list": "- one\n- two\n  - nested\n- three",
    "loose list": "- one\n\n- two",
    "ordered list": "3. three\n4. four\n\n1. one",
    "task list": "- [ ] todo\n- [x] done\n- plain",
    "blockquote": "> quoted *text*\n>\n> > nested",
    "alerts": "> [!NOTE]\n> Noted.\n\n> [!WARNING]\n> Careful, *really*.",
    "table": "| left | center | right | none |\n|:-|:-:|-:|-|\n| 1 | 2 | 3 | 4 |\n| `a` | b |",
    "table without body": "| a | b |\n|---|---|",
    "fences": "```python extra words\nx = 1 < 2\n```\n\n~~~\nplain\n~~~\n\n```\\`a\\`b\nescaped info\n```",
    "indented code": "    indented <code>\n    second line",
    "thematic breaks": "***\n\n---\n\n___",
    "footnotes": "A note[^1], another[^b], and the first again[^1].\n\n[^1]: First *note*.\n[^b]: Second.",
    "raw html": '<div class="x">\n\n*md inside*\n\n</div>\n\ninline <b>bold</b> and <!-- a comment -->',
}


@pytest.mark.parametrize("source", DOCUMENTS.values(), ids=DOCUMENTS.keys())
def test_defaults_build_the_tree_markdown_it_renders(source: str) -> None:
    parser = gfm()
    convert = converter({**RENDERERS, **RAW_HTML}, parser)

    assert html_events(render(convert(source).body)) == html_events(parser.render(source))
