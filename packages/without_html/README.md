# without-html

`without-html` represents HTML as immutable Python values.
You build a tree of nodes with plain function calls,
then render it to a string with a pure function.
There is no template language and no application object,
and the package depends on nothing else in the workspace.
You can use it with [`without-web`](../without_web),
under another framework, or in a script.

```python
from without_asgi import Response, html_content
from without_html import render, table, tbody, td, th, thead, tr


def runs_table(runs):  # a component is a function that returns a node
    return table(
        cls=["table", "table-striped"],
        children=[
            thead(children=tr(children=[th(children="run"), th(children="status")])),
            tbody(children=(run_row(run) for run in runs)),
        ],
    )


def run_row(run):
    return tr(attrs={"id": f"run-{run.id}"}, children=[td(children=run.id), td(children=run.status)])


Response.from_content(200, html_content(render(runs_table(runs))))
```

- **Text is escaped when it is rendered.**
  Only `Markup` and other objects with an `__html__` method render verbatim.
  `Markup` is MarkupSafe's own type,
  so a fragment from Jinja or tdom needs no adapter.
- **The constructors' signatures carry HTML's constraints.**
  A type checker reports a void element with children,
  or a `<script>` whose body isn't `Markup`.
- **A component returns a tree rather than a string.**
  You can render it as part of a page or alone as a fragment.
- **A large page can be streamed.**
  `render_chunks` yields the same output as `render` in pieces,
  so a client starts receiving the page before all of it is rendered.

The [`without-html` guide](https://without.help/without-html/)
covers escaping, attributes, custom elements, caching, and what it costs.
The [API reference](https://without.help/without-html/reference/)
lists every function and type.
