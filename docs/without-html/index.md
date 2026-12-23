# without-html

`without-html` represents HTML as immutable Python values.
You build a tree of nodes with plain function calls,
then render it to a string with a pure function.
The [`without_html` API reference](../without-html/reference.md)
lists every function and type.

```python
from without_html import div, h1, li, render, ul


def menu(items):  # a component is a function that returns a node
    return div(cls="menu", children=[h1(children="Menu"), ul(children=(li(children=i) for i in items))])


render(menu(["tea", "toast"]))
# '<div class="menu"><h1>Menu</h1><ul><li>tea</li><li>toast</li></ul></div>'
```

The package depends on nothing else in the workspace.
You can use it with [`without-web`](../without-web/index.md),
under a different framework, or in a script that writes files.

If you know template engines, the difference is where composition comes from.
A template is text in its own file,
so composing templates needs dedicated syntax: `{% extends %}`, `{% block %}`,
`{% include %}`, and `{% macro %}`.
Here a component is a Python function that returns a value,
so `def` and a function call do the same job.

If you know React, a component has the same shape:
a pure function from data to a tree.
The resemblance ends there.
There is no state, no hooks, no lifecycle, and no reconciliation.
You could build a virtual DOM on the tree, but this package doesn't include one.

## The tree is the interface, not the string

A constructor returns a node, and `render` is a separate function over nodes.
Keeping the two apart has three effects:

- You can render a component as part of a page or alone as a fragment.
- You can combine two components without changing either one.
- Code that needs structure rather than text can work on the tree
  before it is rendered.

A component needs no decorator, base class, or registry.
To move one to another application, move the function.

## Classes, attributes, children

Every constructor for an element with content takes the same three arguments,
all keyword-only.
A [void element](#htmls-own-constraints-live-in-the-signatures),
such as `br`, takes only the first two.

```python
p(cls=["lead", "muted"], attrs={"id": "intro", "hx-get": "/more"}, children=["text ", em(children="here")])
```

### `cls` takes class names

`cls` is one string or several to join with spaces.
Each entry can hold more than one class name.
Entries that are `None` or empty are dropped,
so you can write a conditional class inline:

```python
div(cls=("card", "card-active" if active else None))
```

`cls` is separate from `attrs` because classes are the one attribute
that is routinely assembled from parts.
It is also the only way to set them: `attrs={"class": ...}` raises `ValueError`.
Accepting both would give one attribute two sources to keep in sync.
Refusing the second makes the mistake fail the first time it is written,
rather than later, when someone adds `cls` beside it.
If your component forwards arbitrary attributes,
give it a `cls` parameter of its own and pass that along.

`cls` accepts a sequence or an iterator, but not a `set` or a `Mapping`:

- A `set` would join its names in an order that varies between processes.
- A `Mapping` would join its _keys_,
  so `cls={"card": True, "active": False}` would render both names.
  That spelling is the idiom in JavaScript's
  [classnames](https://github.com/JedWatson/classnames)
  and [clsx](https://github.com/lukeed/clsx), where it means the opposite.

A type checker reports both, but nothing checks for them at runtime.

### `attrs` takes attributes

`attrs` is a mapping, and each name renders exactly as you write it.
Names such as `hx-get`, `data-run-id`, `aria-label`,
and SVG's `viewBox` need no underscore-to-hyphen convention.
The value decides how the attribute renders:

| Value | Renders as |
|---|---|
| a string | the string, escaped |
| an `int` | its digits, since the attributes that take numbers are machine-read |
| `True` | the bare name, such as `disabled` |
| `False` or `None` | nothing: the attribute is left out |

### `children` takes nodes

`children` is one child, or a sequence or iterator of them.
A child is another element, a string, trusted markup
(see [Escaping is a type](#escaping-is-a-type)), or `None`.
`None` renders as nothing, so `card if visible else None` needs no branch.
A generator expression over rows works like any other sequence of children.

A number is not a child.
How a number reads to a person is a formatting decision
(`1000`, `1,000`, or `1_000`), so your application makes it.

The constructor copies the children into a tuple.
It therefore consumes a generator once, when the element is built,
and the element renders the same way every time after that.

## One level of flattening

A constructor flattens an iterable of children one level.
To mix single children with a list of them, unpack the list where you call:

```python
div(children=[header, *rows])
```

An element's children are therefore always flat, which makes it hashable.
Its hash is computed from its tag, its attributes, and its children's hashes,
so equal trees have equal hashes and a tree can be a dictionary key.
Flattening at construction also means that rendering consumes nothing.

### Which iterables are accepted

`children` is typed as a `Sequence` or an `Iterator` rather than any `Iterable`.
A `Mapping` and a `set` are both iterable, and neither means what it looks like:

- `children={"label": value}` would render the keys and drop the values.
- `children={"a", "b"}` would render in an order that varies between processes.

The narrower type lets a type checker report both.
The constructor also raises `TypeError` for both,
since each would otherwise render plausible, wrong output.

The cost is that a type checker also reports iterables that are harmless,
such as `rows.values()`.
Unpack one with `*`: `children=[*rows.values()]`.

### A nested iterable fails when it is rendered

A type checker also reports a nested list, such as `children=[rows]`.
If one gets past the type checker, `render` raises `TypeError`,
and the message names the `*` that fixes it.
The constructor doesn't raise, because a nested list can't render as something
wrong: it can't render at all.
Checking for it at construction would need a second copy of the code
that decides how each kind of child is handled.
`render` has to make that decision for every child anyway,
and escaping bugs appear when two copies of it drift apart.

## Escaping is a type

When you render a tree, text children and attribute values are escaped.
Content of type
[`Markup`](https://markupsafe.palletsprojects.com/en/stable/escaping/)
renders verbatim:

```python
p(children="<script>alert(1)</script>")  # renders escaped
p(children=Markup("<em>trusted</em>"))  # renders verbatim
```

`Markup` is MarkupSafe's own type, exported under its own name,
rather than a local equivalent.
That choice has three consequences:

- A fragment rendered by Jinja, Flask, or tdom is already a `Markup`,
  so it needs no adapter.
- Any object with an `__html__` method renders verbatim as a child.
  Django's `SafeString`, for example, is a `str` with `__html__`
  and no relation to `Markup`.
- `Markup` stays safe through string operations:
  `Markup("<b>") + untrusted` escapes the right-hand side.
  A local `str` subclass could miss that case without any error.

### Escaping happens at render time

An element holds the values you gave it.
If you read `href` back, you get `&` rather than `&amp;`,
and an element is safe to render however it was built.

The cost is that a tree is escaped every time it is rendered,
not once when it is built.
On a 1,000-row table with four attribute values a row,
escaping at render time makes building about a fifth faster
and rendering a fifth to a third slower than escaping at construction.
A tree that is built and rendered once comes out about even.
A cached subtree that is rendered many times pays for its escaping each time.

### Names are checked instead

Tag and attribute names go into the markup verbatim,
so escaping the values around them can't make a bad name safe.
A name assembled from outside input would be an injection point.
The constructors therefore raise `ValueError` for a tag or attribute name
that is empty or contains whitespace, quotes, `/`, `=`, `<`, or `>`.

A tag must also begin with an ASCII letter, as HTML's grammar requires.
A leading `!` or `?` would change what the `<` before it means.
`<!--` opens a comment that runs to the next `-->`,
so everything after such a tag would disappear into it.

A name is normally a literal, so an invalid one is a bug in your own code.
Attribute names are cached once they pass, so a repeated name costs one lookup.

## HTML's own constraints live in the signatures

HTML treats three kinds of element differently.
Each kind has its own constructor signature.

**Void elements**, such as `br`, `img`, and `input_`, have no content.
They return a `VoidElement`, which has no `children` field,
and their constructors have no `children` parameter.

**Raw-text elements** hold content that a browser doesn't parse as markup.
Their constructors take `Markup | None`:

- Escaping the content would corrupt it:
  `a && b` in a script would become `a &amp;&amp; b`.
- Leaving arbitrary text unescaped would be an injection hole.

Requiring `Markup` makes you say that the content is trusted.
A plain string raises `ValueError`.
The raw-text elements are `script`, `style`, `iframe`, `noembed`, `noframes`,
and `xmp`.
The last three are obsolete, so don't use them in a new page.
They are included because browsers still read their content as raw text,
so escaped entities inside them would be shown literally.

**Every other element** takes any `Node` as its children.

Three elements look like raw-text elements but are not,
and escaping their content is correct:

- `noscript` is raw text only when scripting is enabled,
  and then its content is never shown.
  When its content is shown, the browser parses it as markup.
- `textarea` and `title` can't contain tags,
  but the browser still decodes entities inside them.

The constructors are generated from HTML's tag list,
so each one already knows which kind of element it builds.
Four of them have a trailing underscore because the tag is a Python name:
`del_`, `input_`, `map_`, and `object_`.

## Custom elements are first class

To use a custom element, define a constructor for it at module scope,
then call it like `div`:

```python
chart = element_type("x-chart")
spacer = void_element_type("x-spacer")

chart(attrs={"data-series": series}, children=caption(children="Runs per day"))
```

There are three ways to build an element from a tag name:

- `element_type(tag)` checks the tag once, when you define the constructor.
  Use it for a tag that appears more than once.
- `element(tag, ...)` builds one element and checks the tag on every call.
  Use it for a tag that appears once.
- `void_element_type(tag)` defines a constructor for an element
  with no content and no closing tag.
  It is for markup that isn't quite HTML, since HTML's own void elements
  are a closed set and a custom element is never void.

All three refuse the raw-text tags and name the constructor to use instead.
A void `<script>` would have no closing tag,
so the browser would read the rest of the document as script.

Use a custom element for anything the browser has to run itself,
such as a charting library, an editor, or a drag-and-drop area.
The server sets the element's attributes,
and the browser library controls everything inside it.

## Changing an element you already have

Elements are immutable, so `with_attributes` and `with_children`
return a new element with the change applied.
They take their arguments in the same form as the constructors:

```python
el.with_attributes(attrs={"nonce": nonce})  # add, or replace what is there
el.with_attributes(attrs={"id": None})  # remove
el.with_attributes(cls=("card", "active"))  # replace the classes
el.with_children([*el.children, footer])  # append, by naming what was there
```

If you leave `cls` out, the element keeps its classes.
Pass `cls=""` to remove them.

When you replace an attribute, the new value takes the old one's position.
Appending it would have no effect:
when an attribute is repeated, a browser uses the first and ignores the rest.
Names match case-insensitively for the same reason,
since a browser reads `data-id` and `Data-Id` as one attribute.

Don't use `dataclasses.replace` on an element.
It writes the fields directly, which skips the checks a constructor makes.
An attribute name would reach the markup unchecked.
A plain string placed in a `<script>` would be escaped,
and its entities would become part of the program.

## Reading a tree

Three functions read a tree you already have:
`elements_in`, `attribute`, and `text_of`.
You might use them in a link checker that collects each `href`,
a search index that collects headings and text,
or a test that asserts on structure rather than on markup.

```python
found = list(elements_in(page))  # every element, each before its children
hrefs = [attribute(e, "href") for e in found if e.tag == "a"]  # "/search?q=a&b", as given
headings = [text_of(e) for e in found if e.tag in ("h2", "h3")]  # "The render function"
```

- **`elements_in`** yields every element in document order.
  It doesn't look inside `Markup`, which the tree holds as a string.
  Links and ids written in a `Markup` child are therefore not found.
- **`attribute`** returns the value as it was given, or `None` if it is absent.
  A bare attribute reads as `""`, as it does from the DOM's `getAttribute`,
  and a number reads as its digits.
  Classes are under `"class"`, and names match case-insensitively.
- **`text_of`** concatenates the text in document order,
  as the DOM's `textContent` does.
  It parses `Markup` for the text that a browser would show.

## Answering a request

`render` returns a string and knows nothing about HTTP.
To send it as a response, pair it with
[`without-asgi`](../without-asgi/index.md)'s `html_content`,
which encodes the string and sets the content type:

```python
Response.from_content(200, html_content(render(page)))
```

`html_content` takes a string rather than a node,
so `without-asgi` knows nothing about node trees.
You can replace either package without changing the other.

For a whole document, put the `DOCTYPE` constant in front of the root element:

```python
render([DOCTYPE, html(children=[head(children=title(children="runs")), body(children=page)])])
```

## Streaming is the same walk

If a page is large, you can start sending it before all of it is rendered.
`render_chunks` produces the same output as `render`, in the same order,
as an iterator of strings:

```python
for chunk in render_chunks(page):
    ...  # `"".join(render_chunks(page))` is `render(page)`
```

Each chunk joins a fixed number of fragments rather than a number of bytes,
so chunks are roughly even in size.
A large `Markup` child goes out whole, in whichever chunk it falls into.

Streaming costs about 20% more time than `render` for the same tree.
In exchange, the client gets a first chunk sooner,
and the process never holds the whole page as one string.

`render` is still the default choice, because streaming gives up two things:

- You don't know the total length until the last chunk.
- You can't take back a chunk you have sent.
  If rendering fails partway, it is too late to send an error page instead.

## Caching is yours, not this layer's

`without-html` has no render cache.
Because a tree is hashable, you might reach for one keyed on the tree,
but it is usually the wrong tool, for two reasons:

- Building a tree costs more than rendering it,
  so caching only the render saves the smaller half.
- To look up a rebuilt tree that equals the cached one,
  the dictionary compares the two trees in full.

Hashing itself is cheap after the first time.
Since CPython 3.14 a tuple caches its own hash,
so only the first hash of a tree walks all of it.

### Cache components on their arguments

Cache the component function instead:

```python
@cache
def sidebar(tier: str) -> Element:
    return nav(cls="sidebar", children=[...])
```

The key is then a small tuple of arguments, which hashes in nanoseconds.
A tree takes hundreds of microseconds.
A hit also skips building the tree,
which a cache keyed on the tree would have to do first to have a key at all.

Caching on arguments also lets you choose how much to cache.
If a row is mostly stable around one volatile field,
split the row into components and cache the stable one.

### Cache an `Element` or a `Markup`

A cached component can return either type:

- **An `Element`** skips building the tree, the larger half of the work.
  Other code can still walk, hash, transform,
  or render the result more than once.
- **A `Markup`**, from `Markup(render(...))`, skips rendering too.
  A hit costs a few hundred nanoseconds,
  against hundreds of microseconds to rebuild and render the subtree.
  The result is an ordinary child, but nothing can look inside it.

Return `Markup` only where nothing downstream needs the structure.
Both types are immutable, so requests can share a cached value
without copying it.

### Bound the cache

Use an unbounded `@cache` only where the set of possible arguments is bounded.
Otherwise use a bounded cache.
Its eviction bookkeeping costs several times a plain dictionary lookup,
so cache whole components rather than every node.

You can also cache content that changes, by adding a time limit.
This example uses [`cachetools`](https://cachetools.readthedocs.io/)
for a database row that every viewer sees the same way:

```python
@dataclass(frozen=True)
class Run:
    id: str
    status: str


@ttl_cache(maxsize=1_000, ttl=30)
def run_row(run: Run) -> Element:
    return tr(attrs={"id": run.id}, children=[td(children=run.id), td(children=run.status)])
```

`Run` is frozen, so it is hashable and can be the cache key.
Two requests that fetch the same row share one subtree,
and a row whose data changed misses the cache.

## What it costs

`just bench-render` times each renderer over the same workloads,
and fails unless they all produce byte-identical output.
These numbers come from one machine,
so rely on the ratios more than the absolute times.

| | 1,000-row table | 200-card page | ns per element |
|---|---|---|---|
| hand-written f-strings | 0.91 ms | 0.15 ms | ~185 |
| Jinja2 | 1.73 ms | 0.27 ms | ~340 |
| `without-html` | 3.91 ms | 0.85 ms | ~720-1,050 |
| htpy | 18.6 ms | 5.49 ms | ~3,600-6,800 |

A node tree costs about four times what hand-written f-strings do on the table,
and about five and a half times on the attribute-heavy page.
It costs two to three times what a compiled template does.
Compare that with what else the request does:
a page that renders in a few milliseconds might also wait
for a database query and a network round trip.

### The cost is the tree, not the walk

`just bench-render --phases` times building and rendering separately.
Rendering a tree that is already built is _faster_
than rendering the same table from a compiled Jinja template:

| | 1,000-row table |
|---|---|
| `without-html`, build the tree | 2.58 ms |
| `without-html`, render the built tree | 1.48 ms |
| Jinja2, render a compiled template | 1.72 ms |

The phases are timed in a separate run,
so they don't add up to the total in the first table.

Jinja's advantage comes from work its compiler does once per process.
It folds constant markup together, so a closing tag and the next opening tag
become one string, such as `yield '</td><td>'`.
`without-html` allocates an element and walks it on every request instead.

To make a page faster, therefore, build less often.
You can move a static subtree to module scope,
or cache a component that returns `Markup`.
Both do by hand what Jinja's compiler does,
and [caching components](#cache-components-on-their-arguments)
matters more than any change to the renderer.

### What the cost buys

The tree doesn't buy speed.
It also isn't what makes components compose, or lets you render one alone.
Those follow from a component being a function that returns a value,
and a function that returns `Markup` is one too.
It would need no tree,
and it would escape its content when the component returns.

The tree pays for itself when something needs the structure
after the component has returned:

- composing a cached subtree into a larger page and transforming the result
- walking a document with `with_attributes` to add a nonce to every `<script>`
- asserting on structure rather than text in a test
- rendering the same tree to something that isn't HTML

`without-html` gives you the tree and the functions to read and change it,
but the transforms and assertions are yours to write.
If you will never need the structure,
a function returning `Markup` is the cheaper design.
`without-html` bets that, over the life of an application,
having the structure is worth the milliseconds it costs.

### Properties worth knowing when the page gets large

- **Garbage collection makes large trees cost more per element.**
  From 100 to 10,000 rows, `just bench-render --scaling`
  shows the cost per element rising by about 30%.
  With `--gc-off` it rises by about half that,
  because the collector has more live objects to scan as the tree grows.
  In a long-running server, we recommend tuning the collector at startup with
  [`gc.set_threshold`](https://docs.python.org/3/library/gc.html#gc.set_threshold).
- **Attributes are the expensive part.**
  An element with two attributes costs roughly twice one with none,
  because each attribute needs a name check and an escape scan.
  Neither has much room to get faster.
  The name check is one set lookup for a name seen before.
  The escape first tests whether the value contains a special character,
  which beats both `str.translate` and a regular expression by several times
  on real values.

## What this deliberately does not do

- **No template language.**
  Markup is Python, so there is no loader, search path, autoescape setting,
  or second syntax.
  The cost is that a designer can't edit a template file,
  and complex bespoke markup reads worse in Python than in HTML.
- **No components with lifecycle, state, or hooks.**
  A component is a function of its arguments.
  Anything stateful belongs in your application.
- **No render cache.**
  [Caching a component on its arguments](#caching-is-yours-not-this-layers)
  skips building the tree as well as rendering it.
- **No diffing, patching, or client runtime.**
  You could build them on the tree, in a package of their own.
- **No CSS, no widgets, no layout.**
  The browser has those.
  If you use a class scanner such as Tailwind's, write class names whole.
  The scanner can't see a name assembled from fragments,
  such as `f"text-{colour}-500"`.
