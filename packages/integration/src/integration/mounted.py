# The toys' config source: a mounted directory (a Kubernetes ConfigMap, say) parsed into a
# validated value, and parsed again whenever the mount changes. The `without-watch` guide
# carries the same few lines as a recipe; this copy takes its change signals as an argument
# so the tests drive reloads without touching the filesystem.

from __future__ import annotations

from collections.abc import AsyncIterable
from collections.abc import AsyncIterator
from collections.abc import Callable
from pathlib import Path

import yaml
from pydantic import BaseModel


async def reparsed[T](mount: Path, parse: Callable[[Path], T], changes: AsyncIterable[object]) -> AsyncIterator[T]:
    """
    `parse(mount)` once per item of `changes`.

    In a deployment `changes` is `without_watch.watch(mount)`, whose first batch is the
    mount as it stands, so the first value is the config at startup. Watch the directory
    rather than a file in it: the kubelet updates a mount by renaming a new `..data`
    symlink over the old one, which leaves the file's own symlink untouched. A parse that
    raises ends the stream, so a reload that fails validation is never served.
    """
    async for _ in changes:
        yield parse(mount)


def yaml_file[ModelT: BaseModel](model_type: type[ModelT], file_name: str) -> Callable[[Path], ModelT]:
    """A `parse` for `reparsed` that validates the YAML mapping in `mount / file_name` into `model_type`."""

    def parse(mount: Path) -> ModelT:
        return model_type.model_validate(yaml.safe_load((mount / file_name).read_text()))

    return parse
