# A projected ConfigMap or Secret as the kubelet writes one: each version of the files in a
# timestamped directory, a `..data` symlink to the current one, and a symlink per key that
# goes through `..data`. An update renames a fresh `..data` over the old one, so the
# per-key symlinks never change. The guide's mounted-config recipe watches the mount
# directory rather than a file because of this, and these tests pin it.

import sys
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path

import pytest
from without_watch import Backend
from without_watch import Change
from without_watch import Kind
from without_watch import native
from without_watch import polling
from without_watch import watch

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="the kubelet's mounts are Linux's")


def project(mount: Path, version: str, settings: str) -> None:  # pragma: linux only
    """Write one version of the mount the way the kubelet does: files first, then the swap."""
    timestamped = mount / f"..{version}"
    timestamped.mkdir()
    (timestamped / "settings.yaml").write_text(settings)
    (mount / "..data_tmp").symlink_to(timestamped.name)
    (mount / "..data_tmp").replace(mount / "..data")


@pytest.mark.parametrize(
    "make_backend",
    [pytest.param(lambda: polling(timedelta(milliseconds=150)), id="polling"), pytest.param(native, id="native")],
)
async def test_an_update_to_a_projected_mount_reports_its_data_symlink_modified(
    tmp_path: Path, make_backend: Callable[[], Backend]
) -> None:  # pragma: linux only
    project(tmp_path, "2026_01_01", "mode: upper\n")
    (tmp_path / "settings.yaml").symlink_to("..data/settings.yaml")
    batches = watch(tmp_path, backend=make_backend())
    await anext(batches)

    project(tmp_path, "2026_01_02", "mode: lower\n")
    update = await anext(batches)
    await batches.aclose()

    assert Change(tmp_path / "..data", Kind.MODIFIED) in update
    assert not any(change.path == tmp_path / "settings.yaml" for change in update)
