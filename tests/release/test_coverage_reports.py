"""Behavioral tests for scripts/coverage_reports.py."""

from __future__ import annotations

from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import ModuleType
from typing import TextIO, cast

import pytest

from tests.chokepoint_paths import REPO_ROOT

_SCRIPT = REPO_ROOT / "scripts" / "coverage_reports.py"


def _load() -> ModuleType:
    """Load a fresh copy of the coverage report entrypoint."""
    spec = spec_from_file_location("_coverage_reports_under_test", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _OneProcessSpy:
    """Stands in for the single coverage object every report is written from."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []

    def xml_report(self, **kwargs: object) -> float:
        self.calls.append(("xml", kwargs))
        outfile = kwargs["outfile"]
        assert isinstance(outfile, str)
        Path(outfile).write_text("<coverage/>\n", encoding="utf-8")
        return 100.0

    def html_report(self, **kwargs: object) -> float:
        self.calls.append(("html", kwargs))
        directory = kwargs["directory"]
        assert isinstance(directory, str)
        Path(directory).mkdir(parents=True, exist_ok=True)
        (Path(directory) / "index.html").write_text("<html></html>\n", encoding="utf-8")
        return 100.0

    def report(self, **kwargs: object) -> float:
        self.calls.append(("markdown", kwargs))
        handle = kwargs["file"]
        assert isinstance(kwargs["output_format"], str)
        cast("TextIO", handle).write("| name | stmts |\n")
        return 100.0


def test_missing_coverage_file_is_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Absent .coverage refuses with a named error."""
    module = _load()
    monkeypatch.setattr(module, "REPO_ROOT", tmp_path)
    assert module.main() == 1
    assert "Coverage data file not found" in capsys.readouterr().err


def test_one_process_writes_every_format_for_every_surface(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One coverage object produces XML, HTML and Markdown for root and members."""
    module = _load()
    monkeypatch.setattr(module, "REPO_ROOT", tmp_path)
    (tmp_path / ".coverage").touch()
    monkeypatch.setattr(module, "_include_patterns", lambda: {"sdk": "packages/sdk/src"})
    constructed: list[_OneProcessSpy] = []

    def measure() -> _OneProcessSpy:
        spy = _OneProcessSpy()
        constructed.append(spy)
        return spy

    monkeypatch.setattr(module, "_measurement", measure)

    assert module.main() == 0
    assert len(constructed) == 1, "every format must come from ONE coverage process"
    calls = constructed[0].calls

    repo_calls = [kwargs for name, kwargs in calls if kwargs.get("include") is None]
    assert [name for name, kwargs in calls if kwargs.get("include") is None] == ["xml", "html", "markdown"]
    assert repo_calls[0]["outfile"] == str(tmp_path / "coverage_reports" / "coverage.xml")
    assert repo_calls[1]["directory"] == str(tmp_path / "coverage_reports" / "html")
    assert repo_calls[2]["output_format"] == "markdown"

    member_calls = [kwargs for _name, kwargs in calls if kwargs.get("include") is not None]
    assert [kwargs["include"] for kwargs in member_calls] == [["packages/sdk/src/*"]] * 3

    for surface in (tmp_path / "coverage_reports", tmp_path / "coverage_reports" / "sdk"):
        assert (surface / "coverage.xml").is_file(), f"missing XML for {surface}"
        assert (surface / "html" / "index.html").is_file(), f"missing HTML for {surface}"
        assert (surface / "coverage.md").is_file(), f"missing Markdown for {surface}"


def test_include_patterns_derive_from_the_roster(monkeypatch: pytest.MonkeyPatch) -> None:
    """Root and member patterns come from the manifest roster."""
    module = _load()
    monkeypatch.setattr(
        module,
        "roster",
        lambda: [
            {"name": "crawlutron", "path": "."},
            {"name": "sdk", "path": "packages/sdk"},
        ],
    )
    assert module._include_patterns() == {
        "crawlutron": "packages/*/src",
        "sdk": "packages/sdk/src",
    }
