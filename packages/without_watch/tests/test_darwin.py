# The macOS backend's shell against the real FSEvents. What its records mean is tested on
# every platform in `test_fsevents.py`; these check the stream, its callback, and the
# spellings it maps back onto.

import sys

if sys.platform == "darwin":  # pragma: darwin only  # pragma: no branch
    import asyncio
    from collections.abc import AsyncGenerator
    from pathlib import Path

    from without_watch import Hint
    from without_watch import Rescan
    from without_watch import Touched
    from without_watch.darwin import fsevents
    from without_watch.darwin import resolved
    from without_watch.watcher import Latest

    async def until(hints: AsyncGenerator[Hint], wanted: Hint) -> set[Hint]:
        """Every hint up to and including `wanted`, which has to arrive within a few seconds."""
        seen: set[Hint] = set()
        async with asyncio.timeout(5):
            async for hint in hints:
                seen.add(hint)
                if hint == wanted:
                    break
        return seen

    def test_a_directory_resolves_to_its_stored_spelling(tmp_path: Path) -> None:
        (tmp_path / "Stored").mkdir()

        assert resolved(tmp_path / "stored") == (tmp_path / "Stored").resolve()

    async def test_the_stream_opens_with_a_rescan_of_every_root(tmp_path: Path) -> None:
        (tmp_path / "first").mkdir()
        (tmp_path / "second").mkdir()
        roots = (tmp_path / "first", tmp_path / "second")
        hints = fsevents(roots, Latest(frozenset(roots)).stream())

        assert {await anext(hints), await anext(hints)} == {Rescan(root) for root in roots}
        await hints.aclose()

    async def test_a_file_written_is_touched_under_the_root_as_given(tmp_path: Path) -> None:
        # `tmp_path` is under `/var`, which FSEvents reports as `/private/var`.
        hints = fsevents((tmp_path,), Latest(frozenset({tmp_path})).stream())
        await anext(hints)

        (tmp_path / "written.txt").write_text("after the watch")

        await until(hints, Touched(tmp_path / "written.txt"))
        await hints.aclose()

    async def test_a_root_spelled_in_another_case_keeps_the_callers_spelling(tmp_path: Path) -> None:
        (tmp_path / "Root").mkdir()
        root = tmp_path / "root"
        hints = fsevents((root,), Latest(frozenset({root})).stream())
        await anext(hints)

        (tmp_path / "Root" / "inside.txt").write_text("written through the stored spelling")

        await until(hints, Touched(root / "inside.txt"))
        await hints.aclose()

    async def test_a_file_root_is_touched_through_its_directory(tmp_path: Path) -> None:
        style = tmp_path / "style.css"
        style.write_text("before the watch")
        hints = fsevents((style,), Latest(frozenset({tmp_path})).stream())
        assert await anext(hints) == Rescan(style)

        style.write_text("after the watch")

        await until(hints, Touched(style))
        await hints.aclose()
