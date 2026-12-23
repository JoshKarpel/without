from pathlib import Path

import pytest
from without_watch import Rescan
from without_watch import Touched
from without_watch.fsevents import Flag
from without_watch.fsevents import Record
from without_watch.fsevents import Spelling
from without_watch.fsevents import onto
from without_watch.fsevents import to_hints

ROOT = Path("/var/folders/root")
RESOLVED = Path("/private/var/folders/root")
OTHER = Path("/Users/someone/other")
SPELLINGS = (Spelling(resolved=RESOLVED, given=ROOT), Spelling(resolved=OTHER, given=OTHER))
ROOTS = (ROOT, OTHER)

# What FSEvents set on one record for a file created, written, and removed inside one
# latency window, as the macOS CI leg reported it.
CREATED_MODIFIED_REMOVED = Flag(0x11700)


def test_a_reported_path_maps_back_under_the_root_as_given() -> None:

    assert onto(RESOLVED / "inner" / "file.txt", SPELLINGS) == ROOT / "inner" / "file.txt"


def test_a_reported_watched_directory_maps_onto_itself() -> None:

    assert onto(RESOLVED, SPELLINGS) == ROOT


def test_a_path_maps_under_the_deepest_watched_directory_it_lies_in() -> None:
    nested = (
        Spelling(resolved=Path("/private/a"), given=Path("/a")),
        Spelling(resolved=Path("/private/a/b"), given=Path("/linked")),
    )

    assert onto(Path("/private/a/b/file.txt"), nested) == Path("/linked/file.txt")


def test_a_path_in_no_watched_directory_maps_nowhere() -> None:

    assert onto(Path("/private/var/folders/rootless/file.txt"), SPELLINGS) is None


def test_a_record_is_touched_at_its_path_whatever_its_flags_say_happened() -> None:
    records = [Record(path=RESOLVED / "brief.txt", flags=CREATED_MODIFIED_REMOVED)]

    assert to_hints(records, SPELLINGS, ROOTS) == (Touched(ROOT / "brief.txt"),)


@pytest.mark.parametrize("flags", [Flag.MUST_SCAN_SUB_DIRS, Flag.MOUNT, Flag.UNMOUNT])
def test_a_record_leaving_what_is_below_unknown_rescans_its_path(flags: Flag) -> None:
    records = [Record(path=RESOLVED / "inner", flags=flags)]

    assert to_hints(records, SPELLINGS, ROOTS) == (Rescan(ROOT / "inner"),)


@pytest.mark.parametrize(
    "flags",
    [
        Flag.USER_DROPPED | Flag.MUST_SCAN_SUB_DIRS,
        Flag.KERNEL_DROPPED | Flag.MUST_SCAN_SUB_DIRS,
        Flag.ROOT_CHANGED,
    ],
)
def test_a_record_of_lost_events_or_a_moved_watch_rescans_every_root(flags: Flag) -> None:
    records = [Record(path=Path("/"), flags=flags)]

    assert to_hints(records, SPELLINGS, ROOTS) == (Rescan(ROOT), Rescan(OTHER))


@pytest.mark.parametrize("flags", [Flag.HISTORY_DONE, Flag.EVENT_IDS_WRAPPED])
def test_bookkeeping_records_are_no_hints(flags: Flag) -> None:

    assert to_hints([Record(path=Path(), flags=flags)], SPELLINGS, ROOTS) == ()


def test_a_record_outside_every_watched_directory_is_dropped() -> None:
    records = [Record(path=Path("/private/var/folders/elsewhere.txt"), flags=Flag.ITEM_MODIFIED)]

    assert to_hints(records, SPELLINGS, ROOTS) == ()


def test_a_rescan_of_a_file_roots_directory_rescans_that_root() -> None:
    style = Path("/site/style.css")
    spellings = (Spelling(resolved=Path("/private/site"), given=Path("/site")),)
    records = [Record(path=Path("/private/site"), flags=Flag.MUST_SCAN_SUB_DIRS)]

    assert to_hints(records, spellings, (style,)) == (Rescan(style),)


def test_a_record_with_bits_this_module_does_not_name_is_still_touched() -> None:
    records = [Record(path=RESOLVED / "cloned.txt", flags=Flag(0x80000000 | Flag.ITEM_CREATED))]

    assert to_hints(records, SPELLINGS, ROOTS) == (Touched(ROOT / "cloned.txt"),)
