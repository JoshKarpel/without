---
title = "Markdown is a leaf"
published = 2026-03-14
tags = ["design", "markdown"]
---

Markdown becomes a tree where it is parsed,
so a `post:` link is a URL by the time the page is built.
That is the same tree [the last post](post:trees#why-trees) described.[^leaf]

| Phase  | Turns           | Into        |
|--------|-----------------|-------------|
| parse  | markdown        | a `Post`    |
| build  | a `Post`        | a page tree |
| encode | a page tree     | bytes       |

[^leaf]: A leaf converter: called by whoever holds the markdown, and calling nothing back.
