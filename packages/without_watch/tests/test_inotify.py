import os
import struct
from pathlib import Path

import pytest
from without_watch import Rescan
from without_watch import Touched
from without_watch.inotify import WATCHED
from without_watch.inotify import Mask
from without_watch.inotify import RawEvent
from without_watch.inotify import flags
from without_watch.inotify import ignored
from without_watch.inotify import missing
from without_watch.inotify import parse
from without_watch.inotify import reconcile
from without_watch.inotify import to_hints

from .kernel import Kernel

ROOT = Path("/root")
FILE_ROOT = Path("/site/style.css")
ROOTS = (ROOT, FILE_ROOT)
TABLE = {1: ROOT, 2: ROOT / "inner", 3: Path("/site")}


def record(wd: int, mask: Mask, name: bytes = b"", cookie: int = 0, padded_to: int = 0) -> bytes:
    """One `inotify_event` as the kernel packs it, the name NUL-padded to `padded_to` bytes."""
    field = name.ljust(max(padded_to, len(name) + 1 if name else 0), b"\0")
    return struct.pack("iIII", wd, mask, cookie, len(field)) + field


def test_a_read_parses_into_each_record_in_order_with_its_name_unpadded() -> None:
    data = record(7, Mask.CREATE | Mask.ISDIR, b"made", padded_to=16) + record(9, Mask.DELETE_SELF, cookie=4)

    assert parse(data) == (
        RawEvent(wd=7, mask=Mask.CREATE | Mask.ISDIR, cookie=0, name="made"),
        RawEvent(wd=9, mask=Mask.DELETE_SELF, cookie=4, name=None),
    )


def test_a_name_that_is_not_utf_8_decodes_as_the_filesystem_encoding_does() -> None:
    raw = b"caf\xe9"

    (event,) = parse(record(3, Mask.CREATE, raw))

    assert event.name == os.fsdecode(raw)


def test_a_record_cut_off_inside_its_name_raises() -> None:
    with pytest.raises(ValueError, match="past the end"):
        parse(record(3, Mask.CREATE, b"name")[:-2])


@pytest.mark.parametrize(
    ("event", "hints"),
    [
        pytest.param(RawEvent(2, Mask.CREATE | Mask.ISDIR, 0, "new"), (Touched(ROOT / "inner" / "new"),), id="create"),
        pytest.param(RawEvent(1, Mask.CLOSE_WRITE, 0, "f"), (Touched(ROOT / "f"),), id="write"),
        pytest.param(RawEvent(2, Mask.MOVED_FROM, 5, "old"), (Touched(ROOT / "inner" / "old"),), id="moved-from"),
        pytest.param(
            RawEvent(-1, Mask.Q_OVERFLOW, 0, None), (Rescan(ROOT), Rescan(FILE_ROOT)), id="overflow-rescans-every-root"
        ),
        pytest.param(RawEvent(1, Mask.MOVE_SELF, 0, None), (Rescan(ROOT),), id="root-moved"),
        pytest.param(RawEvent(1, Mask.DELETE_SELF, 0, None), (Rescan(ROOT),), id="root-deleted"),
        pytest.param(RawEvent(3, Mask.MOVE_SELF, 0, None), (Rescan(FILE_ROOT),), id="file-roots-directory-moved"),
        pytest.param(RawEvent(2, Mask.DELETE_SELF, 0, None), (), id="inner-directory-deleted-is-its-parents-to-say"),
        pytest.param(RawEvent(2, Mask.IGNORED, 0, None), (Rescan(ROOT / "inner"),), id="dropped-watch-rescans"),
        pytest.param(RawEvent(1, Mask.ATTRIB, 0, None), (), id="directorys-own-attributes"),
        pytest.param(RawEvent(4, Mask.CREATE, 0, "late"), (), id="unknown-wd-dropped"),
    ],
)
def test_each_event_becomes_the_hints_it_stands_for(event: RawEvent, hints: tuple[object, ...]) -> None:
    assert to_hints(TABLE, [event], ROOTS) == hints


def test_only_ignored_events_drop_watches_from_the_table() -> None:
    events = [
        RawEvent(2, Mask.DELETE_SELF, 0, None),
        RawEvent(2, Mask.IGNORED, 0, None),
        RawEvent(1, Mask.IGNORED, 0, None),
    ]

    assert ignored(events) == {1, 2}


def test_a_desired_directory_is_missing_until_some_watch_is_filed_under_it() -> None:
    assert missing(TABLE, frozenset({ROOT, ROOT / "inner", ROOT / "other"})) == {ROOT / "other"}


@pytest.mark.parametrize(
    ("path", "mask"),
    [
        pytest.param(ROOT, WATCHED, id="a-root-follows-a-symlink"),
        pytest.param(Path("/site"), WATCHED, id="a-file-roots-directory-follows-a-symlink"),
        pytest.param(ROOT / "inner", WATCHED | Mask.DONT_FOLLOW, id="anything-walked-does-not"),
    ],
)
def test_only_what_the_caller_named_is_watched_through_a_symlink(path: Path, mask: Mask) -> None:
    assert flags(path, ROOTS) == mask


def test_a_new_directory_is_watched_and_rescanned() -> None:
    kernel = Kernel.of(ROOT, ROOT / "inner")

    reconciled = reconcile({}, frozenset({ROOT, ROOT / "inner"}), (ROOT,), kernel.add_watch)

    assert dict(reconciled.table) == {kernel.wd(ROOT): ROOT, kernel.wd(ROOT / "inner"): ROOT / "inner"}
    assert set(reconciled.hints) == {Rescan(ROOT), Rescan(ROOT / "inner")}


def test_a_file_roots_directory_rescans_the_file_root_too() -> None:
    kernel = Kernel.of(Path("/site"))

    reconciled = reconcile({}, frozenset({Path("/site")}), (FILE_ROOT,), kernel.add_watch)

    assert set(reconciled.hints) == {Rescan(Path("/site")), Rescan(FILE_ROOT)}


def test_a_renamed_directory_keeps_its_watch_rebound_to_the_new_path() -> None:
    kernel = Kernel.of(ROOT, ROOT / "before")
    table = reconcile({}, frozenset(kernel.dirs), (ROOT,), kernel.add_watch).table
    kept = kernel.wd(ROOT / "before")
    kernel.rename(ROOT / "before", ROOT / "after")

    reconciled = reconcile(table, frozenset(kernel.dirs), (ROOT,), kernel.add_watch)

    assert (dict(reconciled.table), reconciled.remove, reconciled.hints) == (
        {kernel.wd(ROOT): ROOT, kept: ROOT / "after"},
        frozenset(),
        (Rescan(ROOT / "after"),),
    )


def test_a_directory_made_where_another_was_renamed_from_gets_a_watch_of_its_own() -> None:
    kernel = Kernel.of(ROOT, ROOT / "a")
    table = reconcile({}, frozenset(kernel.dirs), (ROOT,), kernel.add_watch).table
    kernel.rename(ROOT / "a", ROOT / "b")
    kernel.mkdir(ROOT / "a")

    reconciled = reconcile(table, frozenset(kernel.dirs), (ROOT,), kernel.add_watch)

    assert dict(reconciled.table) == {kernel.wd(path): path for path in kernel.dirs}
    assert set(reconciled.hints) == {Rescan(ROOT / "a"), Rescan(ROOT / "b")}


def test_a_directory_no_longer_desired_has_its_watch_removed() -> None:
    kernel = Kernel.of(ROOT, ROOT / "pruned")
    table = reconcile({}, frozenset(kernel.dirs), (ROOT,), kernel.add_watch).table

    reconciled = reconcile(table, frozenset({ROOT}), (ROOT,), kernel.add_watch)

    assert (dict(reconciled.table), reconciled.remove, reconciled.hints) == (
        {kernel.wd(ROOT): ROOT},
        {kernel.wd(ROOT / "pruned")},
        (),
    )


def test_a_directory_gone_before_its_watch_is_added_is_skipped() -> None:
    kernel = Kernel.of(ROOT)

    reconciled = reconcile({}, frozenset({ROOT, ROOT / "gone"}), (ROOT,), kernel.add_watch)

    assert (dict(reconciled.table), reconciled.hints) == ({kernel.wd(ROOT): ROOT}, (Rescan(ROOT),))
