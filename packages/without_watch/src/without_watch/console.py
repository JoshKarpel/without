"""
The `without-watch` console script, which has to run whether or not the `cli` extra is installed.

An installer writes a package's console scripts even when the extra they need was left out,
so this module imports nothing from the extra until it is called.
The command itself belongs in `without_watch.cli`.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from collections.abc import Sequence
from importlib import import_module

EXTRA = frozenset({"without_cli", "without_subprocess"})


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command, or exit with 1 and say which extra to install when its packages are missing."""
    try:
        cli = import_module("without_watch.cli")
    except ModuleNotFoundError as error:
        # Any other missing module is a bug or a broken install, which the extra wouldn't fix.
        if error.name not in EXTRA:
            raise
        sys.stderr.write("without-watch: this command needs the `cli` extra; install 'without-watch[cli]'\n")
        return 1
    command: Callable[[Sequence[str] | None], int] = cli.main
    return command(argv)
