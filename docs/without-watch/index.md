# without-watch

A file watcher: a stream of settled batches of filesystem changes under a set of roots,
on Linux, macOS, and Windows,
built on the operating systems' own interfaces through `ctypes`,
with no compiled extension and no async framework underneath.
The design is in
[`plans/file-watching.md`](https://github.com/JoshKarpel/without/blob/main/plans/file-watching.md),
and the [`without_watch` API reference](reference.md) lists what the package exports.
