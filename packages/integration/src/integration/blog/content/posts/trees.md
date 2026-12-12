---
title = "Pages are trees"
published = 2026-02-10
tags = ["design", "html"]
---

A page is a `without-html` tree, built by a function and rendered once at the end.

## Why trees

A tree can be read after it is built,
so the link check and a search index work on structure rather than on text.

![Parse, build, and encode, in order](/images/pipeline.svg)

```python
def build_post(post: Post, style: str) -> Element:
    return page(post.title, article(children=post.body), style)
```
