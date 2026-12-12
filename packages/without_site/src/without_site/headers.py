"""
Response headers for a static host, as values, and the `_headers` file Cloudflare reads
them from.

A host that serves files can still be told which headers to send with them: a cache
policy, a content security policy, a canonical link. Cloudflare (Workers static assets
and Pages) reads them from a file named `_headers` at the site's root, a format Netlify
originated. The rules are values a script builds and checks against the site's own
paths, so a rule that matches nothing, or two rules that each set the same header on
one URL, fail the build rather than going out silently wrong.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from collections.abc import Mapping
from dataclasses import dataclass
from itertools import combinations
from types import MappingProxyType

from without_asgi import IMMUTABLE_CACHE_CONTROL

from without_site.paths import DIRECTORY_INDEX
from without_site.paths import Layout

# Cloudflare's limits on a `_headers` file: how many rules it reads, and how long any one
# line may be, indentation, name, and value included.
MAX_HEADER_RULES = 100
MAX_HEADER_LINE = 2_000

# The characters a browser sends in a URL path as they are, without percent-encoding
# them: RFC 3986's unreserved characters, its sub-delimiters, `:`, `@`, and `/`. A
# pattern or redirect path holds only these, since how Cloudflare matches a
# percent-encoded path against one is not documented, and a pattern that silently never
# matches is the failure this module exists to prevent.
PLAIN_PATH = re.compile(r"[A-Za-z0-9\-._~!$&'()*+,;=:@/]*")

# A `:name` in a pattern or a redirect source, which Cloudflare reads as a placeholder
# matching one segment rather than as the literal text.
PLACEHOLDER = re.compile(r":[A-Za-z]")

# A header's name, an RFC 9110 token.
TOKEN = re.compile(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+")

# The header `immutable_rules` sets: the file at a fingerprinted path never changes, so a
# browser keeps it for a year without asking again. The same value `without_asgi` sends.
# Read-only, since every rule `immutable_rules` returns holds this one mapping.
CACHE_FOREVER: Mapping[str, str] = MappingProxyType({"Cache-Control": IMMUTABLE_CACHE_CONTROL.decode()})


@dataclass(frozen=True, slots=True)
class HeaderRule:
    """
    Headers a host sends with every response whose URL matches `pattern`.

    `pattern` is a URL path, with at most one `*`, which matches any run of characters
    (none included): `/assets/*` matches every URL under `/assets/`, and
    `/assets/` itself. It holds only characters a browser sends without
    percent-encoding, and no `:name` placeholder.

    Each header's name is an HTTP token and its value fits on one line, since the file
    writes each header as a line of its own.
    """

    pattern: str
    headers: Mapping[str, str]

    def __post_init__(self) -> None:
        if not self.pattern.startswith("/"):
            raise ValueError(f"a header rule's pattern is a URL path starting with '/': {self.pattern!r}")
        plain_path(self.pattern, "a header rule's pattern")
        if self.pattern.count("*") > 1:
            raise ValueError(f"a header rule's pattern has at most one '*': {self.pattern!r}")
        if not self.headers:
            raise ValueError(f"a header rule sets at least one header: {self.pattern!r}")
        for name, value in self.headers.items():
            if TOKEN.fullmatch(name) is None or name.startswith("!"):
                raise ValueError(f"a header's name is an HTTP token not starting with '!': {name!r}")
            if value != value.strip() or not value or any(character in value for character in "\r\n\0"):
                raise ValueError(
                    f"a header's value is one line, not empty, with no space at either end: {name}: {value!r}"
                )

    def matches(self, url: str) -> bool:
        """Whether a request for `url` gets this rule's headers."""
        prefix, star, suffix = self.pattern.partition("*")
        if not star:
            return url == self.pattern
        return len(url) >= len(prefix) + len(suffix) and url.startswith(prefix) and url.endswith(suffix)


def plain_path(path: str, what: str) -> None:
    """
    Raise unless `path` holds only characters a browser sends as they are, and no
    `:name` that Cloudflare would read as a placeholder.
    """
    if PLAIN_PATH.fullmatch(path) is None:
        raise ValueError(
            f"{what} holds only characters a browser sends without percent-encoding, "
            f"since how a host matches an encoded one is undocumented: {path!r}"
        )
    if PLACEHOLDER.search(path) is not None:
        raise ValueError(f"{what} holds no ':name', which the host reads as a placeholder: {path!r}")


def headers_file(rules: Iterable[HeaderRule], paths: Iterable[str], *, layout: Layout = DIRECTORY_INDEX) -> bytes:
    """
    The `_headers` file that sends each rule's headers, checked against the site's
    `paths` as `layout` serves them.

    ```python
    rules = [*immutable_rules(fingerprinted, files), HeaderRule("/*", {"X-Frame-Options": "DENY"})]
    files = disjoint(files, {"/_headers": headers_file(rules, files)})
    ```

    Raises `ValueError` for a rule that matches none of the site's URLs, which sends
    nothing and is usually a typo, and for a header two rules each set on one URL.
    Cloudflare sends every matching rule's headers and joins a repeated one with a comma,
    which is right for a list (`Link`) and wrong for a policy (`Cache-Control: no-cache,
    public, max-age=31536000, immutable` caches by whichever directive a cache reads
    first), so a header goes in one rule per URL. Also raises past Cloudflare's limits:
    `MAX_HEADER_RULES` rules, and `MAX_HEADER_LINE` characters on any line.

    The rules are written in the order given. A file the host serves as a response it
    generates (a Worker's own response, or a redirect) gets none of them.
    """
    rules = tuple(rules)
    if len(rules) > MAX_HEADER_RULES:
        raise ValueError(f"{len(rules)} header rules is more than the {MAX_HEADER_RULES} the host reads")
    urls = [layout.url_for(path) for path in paths]
    unmatched = [rule.pattern for rule in rules if not any(rule.matches(url) for url in urls)]
    if unmatched:
        raise ValueError(f"header rules that match none of the site's URLs: {', '.join(unmatched)}")
    clashes = [
        f"{url} gets {name} from both {first.pattern} and {second.pattern}"
        for first, second in combinations(rules, 2)
        for name in shared_names(first, second)
        for url in urls
        if first.matches(url) and second.matches(url)
    ]
    if clashes:
        raise ValueError("headers more than one rule sets on the same URL:\n" + "\n".join(clashes))
    lines = [line for rule in rules for line in rule_lines(rule)]
    long = [line.strip() for line in lines if len(line) > MAX_HEADER_LINE]
    if long:
        raise ValueError(f"lines longer than the {MAX_HEADER_LINE} characters the host reads: {', '.join(long)}")
    return "".join(f"{line}\n" for line in lines).encode()


def shared_names(first: HeaderRule, second: HeaderRule) -> list[str]:
    """The headers both rules set, compared as HTTP compares names, without case."""
    names = {name.lower() for name in second.headers}
    return [name for name in first.headers if name.lower() in names]


def rule_lines(rule: HeaderRule) -> list[str]:
    """`rule` as the file's lines: its pattern, then each header indented beneath it."""
    return [rule.pattern, *(f"  {name}: {value}" for name, value in rule.headers.items())]


def immutable_rules(
    fingerprinted: Iterable[str], paths: Iterable[str], *, layout: Layout = DIRECTORY_INDEX
) -> tuple[HeaderRule, ...]:
    """
    Rules telling browsers to keep each of the `fingerprinted` files forever, as few as
    the site's `paths` allow.

    ```python
    style = hashed("/assets/style.css", ...)
    rules = immutable_rules([style.path, *images.keys()], files)
    ```

    `fingerprinted` are the paths `hashed` returned, which the script holds, since a
    fingerprinted file is one whose path changes whenever its bytes do. Each gets
    `Cache-Control: public, max-age=31536000, immutable`, under the shallowest
    directory that holds only fingerprinted files (`/assets/*` for everything under
    `/assets/`), or under its own path when every directory above it holds something
    else as well. The host reads at most `MAX_HEADER_RULES` rules, so a site with many
    fingerprinted files keeps them under one directory of their own.

    Raises `ValueError` for a fingerprinted path that is not one of `paths`, which would
    give a URL the site does not serve a policy for a file that does not exist.
    """
    fingerprinted = frozenset(fingerprinted)
    paths = frozenset(paths)
    missing = sorted(fingerprinted - paths)
    if missing:
        raise ValueError(f"fingerprinted paths the site does not serve: {', '.join(missing)}")
    forever = frozenset(layout.url_for(path) for path in fingerprinted)
    # Every directory a rule `<directory>*` would cover something other than a
    # fingerprinted file in, which is every directory above it, and a page's own URL.
    mixed = {directory for path in paths - fingerprinted for directory in directories_over(layout.url_for(path))}
    patterns = {
        next((f"{directory}*" for directory in directories_over(url) if directory not in mixed), url) for url in forever
    }
    return tuple(HeaderRule(pattern, CACHE_FOREVER) for pattern in sorted(patterns))


def directories_over(url: str) -> list[str]:
    """
    Every directory a `<directory>*` pattern matching `url` could name, shallowest first:
    `/`, `/a/`, and `/a/b/` for `/a/b/c.css`, and `/a/b/` itself for the page `/a/b/`.
    """
    return [url[: index + 1] for index, character in enumerate(url) if character == "/"]
