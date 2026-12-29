from __future__ import annotations

import sys

import pytest
from without_watch.console import main


def uninstall(monkeypatch: pytest.MonkeyPatch, module: str) -> None:
    """Make importing `module` fail as though it were not installed, and the command's module import afresh."""
    monkeypatch.delitem(sys.modules, "without_watch.cli", raising=False)
    monkeypatch.setitem(sys.modules, module, None)


def test_the_script_runs_the_command(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--help"]) == 0
    assert capsys.readouterr().out.startswith("usage: without-watch")


@pytest.mark.parametrize("module", ["without_cli", "without_subprocess"])
def test_a_missing_extra_is_named_in_place_of_a_traceback(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], module: str
) -> None:
    uninstall(monkeypatch, module)
    assert main(["--help"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "without-watch: this command needs the `cli` extra; install 'without-watch[cli]'\n"


def test_a_missing_module_the_extra_does_not_install_is_raised(monkeypatch: pytest.MonkeyPatch) -> None:
    uninstall(monkeypatch, "without_watch.polling")
    with pytest.raises(ModuleNotFoundError, match=r"without_watch\.polling"):
        main(["--help"])
