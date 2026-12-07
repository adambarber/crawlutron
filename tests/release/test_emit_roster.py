"""Behavior tests for the roster emit entrypoint on scratch git repositories."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.release.emit_roster import TAG_TREE_MISMATCH, main
from tests.release._scratch_repo import commit, stand_up, tag, write

ONE_ENTRY = {
    "name": "one",
    "selector": "one",
    "version": "2.0.0",
    "tag": "one-v2.0.0",
    "path": "packages/one",
}


def _emit(
    monkeypatch: pytest.MonkeyPatch, root: Path, tmp_path: Path, release_tag: str | None = ""
) -> tuple[int, Path]:
    """Run the entrypoint at ``root`` and return its code plus GITHUB_OUTPUT path."""
    output = tmp_path / "github_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    if release_tag is None:
        monkeypatch.delenv("RELEASE_TAG", raising=False)
    else:
        monkeypatch.setenv("RELEASE_TAG", release_tag)
    return main(root), output


def _lines(output: Path) -> dict[str, str]:
    return dict(line.split("=", 1) for line in output.read_text(encoding="utf-8").splitlines())


def test_a_repository_with_no_tags_emits_an_empty_roster(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """No tags at HEAD emits zero packages, an empty root version, and no selection.

    Forcing the released filter to keep every entry reds this row on both the count
    and ``packages=[]``; the same file stays green on a fully tagged clone.
    """
    root = stand_up(tmp_path / "repo")

    code, output = _emit(monkeypatch, root, tmp_path)

    assert code == 0
    lines = _lines(output)
    assert lines["packages"] == "[]"
    assert lines["root_version"] == ""
    assert lines["selected"] == "[]"
    assert capsys.readouterr().out.strip() == "0 package(s) tagged; root=not released; selected=(none)"


def test_one_tag_selects_that_component_and_reports_the_root_unreleased(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Exactly one released entry is selected; the untagged root is not released."""
    root = stand_up(tmp_path / "repo")
    tag(root, "one-v2.0.0")

    code, output = _emit(monkeypatch, root, tmp_path)

    assert code == 0
    lines = _lines(output)
    assert json.loads(lines["packages"]) == [ONE_ENTRY]
    assert json.loads(lines["selected"]) == [ONE_ENTRY]
    assert lines["root_version"] == ""
    assert capsys.readouterr().out.strip() == "1 package(s) tagged; root=not released; selected=one"


def test_two_tags_are_ambiguous_and_select_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Two released entries with no explicit tag fail closed: count 2, selection empty.

    Dropping ``len(matches) == 1`` reds this row on ``selected=(none)`` while the
    zero-tag row above stays green, so the two failure modes stay distinguishable.
    """
    root = stand_up(tmp_path / "repo")
    tag(root, "one-v2.0.0")
    tag(root, "crawlutron-v1.0.0")

    code, output = _emit(monkeypatch, root, tmp_path)

    assert code == 0
    lines = _lines(output)
    assert [entry["name"] for entry in json.loads(lines["packages"])] == ["crawlutron", "one"]
    assert lines["selected"] == "[]"
    assert lines["root_version"] == "1.0.0"
    assert capsys.readouterr().out.strip() == "2 package(s) tagged; root=1.0.0; selected=(none)"


def test_a_non_empty_payload_is_written_with_compact_separators(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A non-empty roster is serialized compactly, not with json.dumps default spacing.

    Default separators red this row; a missing ``packages=`` line fails the key
    lookup instead of letting the loop pass silently.
    """
    root = stand_up(tmp_path / "repo")
    tag(root, "one-v2.0.0")

    code, output = _emit(monkeypatch, root, tmp_path)

    assert code == 0
    lines = _lines(output)
    assert lines["packages"] == (
        '[{"name":"one","selector":"one","version":"2.0.0","tag":"one-v2.0.0","path":"packages/one"}]'
    )
    assert json.loads(lines["packages"]) == [ONE_ENTRY]


def test_an_unset_release_tag_emits_the_whole_roster(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """With no RELEASE_TAG at all, the full manifest roster is emitted."""
    root = stand_up(tmp_path / "repo")

    code, output = _emit(monkeypatch, root, tmp_path, release_tag=None)

    assert code == 0
    lines = _lines(output)
    assert [entry["name"] for entry in json.loads(lines["packages"])] == ["crawlutron", "one"]
    assert lines["root_version"] == "1.0.0"
    assert lines["selected"] == "[]"
    assert capsys.readouterr().out.strip() == "2 package(s) tagged; root=1.0.0; selected=(none)"


def test_a_missing_github_output_is_an_environment_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A missing GITHUB_OUTPUT exits 2 with the named environment error."""
    root = stand_up(tmp_path / "repo")
    monkeypatch.setenv("RELEASE_TAG", "")
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)

    with pytest.raises(SystemExit) as exit_info:
        main(root)

    assert exit_info.value.code == 2
    assert "GITHUB_OUTPUT environment variable is required" in capsys.readouterr().err


def test_a_tag_on_another_commit_refuses_the_roster(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A tag naming an older commit exits 4 and writes no GITHUB_OUTPUT."""
    root = stand_up(tmp_path / "repo")
    tag(root, "one-v2.0.0")
    write(root / "later.txt", "later\n")
    commit(root, "later commit")

    code, output = _emit(monkeypatch, root, tmp_path, release_tag="one-v2.0.0")

    assert code == 4
    assert TAG_TREE_MISMATCH in capsys.readouterr().err
    assert not output.exists()


def test_a_tag_that_does_not_resolve_refuses_the_roster(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An unknown tag exits 4 with the named mismatch, not a silent zero-count roster."""
    root = stand_up(tmp_path / "repo")

    code, output = _emit(monkeypatch, root, tmp_path, release_tag="one-v99.99.99")

    assert code == 4
    assert TAG_TREE_MISMATCH in capsys.readouterr().err
    assert not output.exists()


def test_an_unresolvable_roster_returns_the_roster_failure_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A root that is not a git repository exits 3, not a traceback."""
    root = tmp_path / "not_a_repo"
    write(root / "pyproject.toml", '[project]\nname = "app"\nversion = "1.0.0"\n')

    code, output = _emit(monkeypatch, root, tmp_path)

    assert code == 3
    assert "Roster resolution failed" in capsys.readouterr().err
    assert not output.exists()
