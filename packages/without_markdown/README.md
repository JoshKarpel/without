# without-markdown

`without-markdown` converts markdown into [`without-html`](../without_html) trees.
It parses with
[markdown-it-py](https://github.com/executablebooks/markdown-it-py),
then calls one function for each node to produce that node's HTML.
You can replace any of those functions,
so you decide how a heading anchor, a cross-reference,
or a mermaid block renders without searching the output for it afterwards.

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

The output is a tree rather than a string.
A page can place it, a search index can read it, and a link checker can walk it.

Raw HTML is escaped unless you build a converter with `RAW_HTML`.
Build one converter for markdown you trust and another for markdown you don't.

The [`without-markdown` guide](https://without.help/without-markdown/)
covers writing a renderer, the default parser, and what the package leaves out.
The [API reference](https://without.help/without-markdown/reference/)
lists every function and type.
