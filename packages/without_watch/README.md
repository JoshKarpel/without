# without-watch

`without-watch` watches files and directories on Linux, macOS, and Windows,
and yields each settled burst of changes as one batch.
It calls the operating systems' own interfaces through `ctypes`,
so it installs no compiled extension and no async framework.
The `cli` extra adds a `without-watch` command
that reruns a command on each change.

See the [`without-watch` guide](https://without.help/without-watch/).
