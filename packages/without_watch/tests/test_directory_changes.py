import struct
from pathlib import Path

import pytest
from without_watch import Rescan
from without_watch import Touched
from without_watch.directory_changes import HEADER
from without_watch.directory_changes import Action
from without_watch.directory_changes import Record
from without_watch.directory_changes import parse
from without_watch.directory_changes import to_hints

ROOT = Path("/root")


def packed(*records: tuple[Action, str]) -> bytes:
    """Records laid out as the kernel lays them out: each DWORD-aligned, the last with no next."""
    chunks = []
    for index, (action, name) in enumerate(records):
        encoded = name.encode("utf-16-le")
        size = HEADER.size + len(encoded)
        aligned = size + -size % 4
        following = 0 if index == len(records) - 1 else aligned
        chunks.append(HEADER.pack(following, action, len(encoded)) + encoded + b"\0" * (aligned - size))
    return b"".join(chunks)


def test_records_parse_in_order() -> None:
    data = packed((Action.ADDED, "Mixed.txt"), (Action.RENAMED_NEW_NAME, "sub\\deep.txt"))

    assert parse(data) == (
        Record(action=Action.ADDED, name="Mixed.txt"),
        Record(action=Action.RENAMED_NEW_NAME, name="sub\\deep.txt"),
    )


def test_parsing_stops_at_the_record_with_no_next() -> None:
    data = packed((Action.MODIFIED, "a"), (Action.REMOVED, "b")) + b"left over from an earlier read"

    assert parse(data) == (Record(action=Action.MODIFIED, name="a"), Record(action=Action.REMOVED, name="b"))


def test_a_record_leading_past_the_end_of_the_read_raises() -> None:
    data = packed((Action.ADDED, "a"), (Action.ADDED, "b"))[:16]

    with pytest.raises(struct.error):
        parse(data)


def test_a_name_running_past_the_end_of_the_read_raises() -> None:
    data = packed((Action.ADDED, "truncated.txt"))[:-4]

    with pytest.raises(ValueError, match="past the end"):
        parse(data)


def test_each_record_is_touched_under_the_directory_whatever_its_action() -> None:
    records = [
        Record(action=Action.RENAMED_OLD_NAME, name="before.txt"),
        Record(action=Action.RENAMED_NEW_NAME, name="sub\\after.txt"),
    ]

    assert to_hints(ROOT, records, (ROOT,)) == (Touched(ROOT / "before.txt"), Touched(ROOT / "sub" / "after.txt"))


def test_an_overflow_rescans_the_watched_directory() -> None:

    assert to_hints(ROOT, None, (ROOT,)) == (Rescan(ROOT),)


def test_an_overflow_of_a_file_roots_directory_rescans_that_root() -> None:
    style = Path("/site/style.css")

    assert to_hints(Path("/site"), None, (style,)) == (Rescan(style),)
