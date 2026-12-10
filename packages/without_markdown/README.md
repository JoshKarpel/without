# without-markdown

Markdown into [`without-html`](../without_html) trees. The converter parses with
[markdown-it-py](https://github.com/executablebooks/markdown-it-py) and hands each node
to a function you can replace, so a heading anchor, a cross-reference, or a mermaid
block becomes the right HTML at the moment it is parsed, and nothing has to find it
again in the output afterwards.

```python
from without_html import pre, render, table
from without_markdown import RAW_HTML, RENDERERS, converter


def fence(node, children):  # a mermaid block, decided where it is parsed
    if node.info.strip() == "mermaid":
        return pre(cls="mermaid", children=node.content)
    return RENDERERS["fence"](node, children)


posts = converter(
    {
        **RENDERERS,
        **RAW_HTML,  # this markdown is the site author's own, so its raw HTML passes through
        "fence": fence,
        "table": lambda node, children: table(cls="striped", children=children),
    }
)
comments = converter()  # the defaults: a visitor's raw HTML renders as escaped text

document = posts(source)
document.front_matter  # the raw text between the `---` fences, for you to parse
render(document.body)
```

The output is a tree, not a string, so a page can place it, a search index can read
it, and a link checker can walk it. Raw HTML is escaped unless a converter is built
with `RAW_HTML`, so which markdown is trusted is decided by which converter a call site
uses.

See the
[`without-markdown` guide](https://without.help/without-markdown/)
(with the [API reference](https://without.help/without-markdown/reference/))
for the renderer contract, the parser it uses by default, and what it deliberately
does not do.
