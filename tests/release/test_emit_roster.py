"""Behavior tests for the roster emit entrypoint on scratch git repositories."""

from __future__ import annotations

import json
import runpy
from pathlib import Path

import pytest

from scripts.release import emit_roster
from scripts.release.emit_roster import TAG_TREE_MISMATCH, main
from tests.release._scratch_repo import commit, pack_tag, stand_up, tag, write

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
    stderr = capsys.readouterr().err
    assert "Roster resolution failed" in stderr
    assert "Traceback" not in stderr
    assert len(stderr.strip().splitlines()) == 1
    assert not output.exists()


BROKEN_MANIFESTS = (
    pytest.param("pyproject.toml", "[project\nname = broken\n", id="root-malformed"),
    pytest.param("pyproject.toml", "[tool.uv.workspace]\nmembers = []\n", id="root-no-project"),
    pytest.param("pyproject.toml", '[project]\nname = "crawlutron"\n', id="root-no-version"),
    pytest.param("packages/one/pyproject.toml", "[project\nname = one\n", id="member-malformed"),
)


@pytest.mark.parametrize(("relative", "document"), BROKEN_MANIFESTS)
def test_a_broken_manifest_returns_the_roster_failure_code(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    relative: str,
    document: str,
) -> None:
    """Every known manifest failure exits 3 with the named roster error.

    Catching only RuntimeError at the emit boundary reds each case with its raw
    OSError/TOMLDecodeError/KeyError traceback, so a narrower catch cannot pass.
    """
    root = stand_up(tmp_path / "repo")
    write(root / relative, document)

    code, output = _emit(monkeypatch, root, tmp_path)

    assert code == 3
    stderr = capsys.readouterr().err
    assert "Roster resolution failed" in stderr
    assert "Traceback" not in stderr
    assert len(stderr.strip().splitlines()) == 1
    assert not output.exists()


def test_a_missing_manifest_returns_the_roster_failure_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A repository whose root manifest is gone exits 3, not a FileNotFoundError traceback."""
    root = stand_up(tmp_path / "repo")
    (root / "pyproject.toml").unlink()

    code, output = _emit(monkeypatch, root, tmp_path)

    assert code == 3
    stderr = capsys.readouterr().err
    assert "Roster resolution failed" in stderr
    assert "Traceback" not in stderr
    assert len(stderr.strip().splitlines()) == 1
    assert not output.exists()


NON_UTF8_MANIFESTS = (
    pytest.param("pyproject.toml", id="root-non-utf8"),
    pytest.param("packages/one/pyproject.toml", id="member-non-utf8"),
)


@pytest.mark.parametrize("relative", NON_UTF8_MANIFESTS)
def test_a_non_utf8_manifest_returns_the_roster_failure_code(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    relative: str,
) -> None:
    """A manifest whose bytes are not UTF-8 exits 3, not a UnicodeDecodeError traceback.

    ``UnicodeDecodeError`` is a ``ValueError``, not an ``OSError``, so only an explicit
    entry in the boundary tuple contracts it; the same manifest read as valid UTF-8 stays green.
    """
    root = stand_up(tmp_path / "repo")
    (root / relative).write_bytes(b'[project]\nname = "crawl\xffutron"\nversion = "1.0.0"\n')

    code, output = _emit(monkeypatch, root, tmp_path)

    assert code == 3
    stderr = capsys.readouterr().err
    assert "Roster resolution failed" in stderr
    assert "Traceback" not in stderr
    assert len(stderr.strip().splitlines()) == 1
    assert not output.exists()


def test_a_non_utf8_tag_name_returns_the_roster_failure_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A tag whose name is not UTF-8 bytes exits 3, not a decode traceback.

    The raw byte cannot live in a ref filename here, so it is packed; git still reads it
    and ``git tag --points-at`` hands back bytes no UTF-8 decode accepts.
    """
    root = stand_up(tmp_path / "repo")
    pack_tag(root, b"one-v2.0.0-\xff")

    code, output = _emit(monkeypatch, root, tmp_path)

    assert code == 3
    stderr = capsys.readouterr().err
    assert "Roster resolution failed" in stderr
    assert "Traceback" not in stderr
    assert len(stderr.strip().splitlines()) == 1
    assert not output.exists()


def test_an_absolute_member_pattern_returns_the_roster_failure_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A relative-path refusal exits 3 even when the absolute path does not exist."""
    root = stand_up(tmp_path / "repo")
    write(
        root / "pyproject.toml",
        '[tool.uv.workspace]\nmembers = ["/no-such-member-root"]\n\n'
        '[project]\nname = "crawlutron"\nversion = "1.0.0"\n',
    )

    code, output = _emit(monkeypatch, root, tmp_path)

    assert code == 3
    stderr = capsys.readouterr().err
    assert "must be a relative path inside the repository root" in stderr
    assert "Traceback" not in stderr
    assert not output.exists()


def test_an_absolute_existing_member_directory_returns_the_roster_failure_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An absolute pattern naming a real directory outside the root exits 3.

    Without the absolute refusal the directory branch accepts it and ``_entry``'s
    ``relative_to`` raises a bare ValueError the emit boundary never catches.
    """
    root = stand_up(tmp_path / "repo")
    elsewhere = tmp_path / "elsewhere"
    write(elsewhere / "pyproject.toml", '[project]\nname = "elsewhere"\nversion = "9.9.9"\n')
    write(
        root / "pyproject.toml",
        f'[tool.uv.workspace]\nmembers = ["{elsewhere}"]\n\n'
        '[project]\nname = "crawlutron"\nversion = "1.0.0"\n',
    )

    code, output = _emit(monkeypatch, root, tmp_path, release_tag=None)

    assert code == 3
    stderr = capsys.readouterr().err
    assert "must be a relative path inside the repository root" in stderr
    assert "Traceback" not in stderr
    assert not output.exists()


def test_a_member_pattern_escaping_the_root_returns_the_roster_failure_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A relative pattern naming a directory outside the root exits 3, not a traceback.

    ``..`` is relative yet reaches a real manifest outside the root, so only the
    inside-the-root clause refuses it; an absolute-only check leaves this row red.
    """
    root = stand_up(tmp_path / "repo")
    write(tmp_path / "pyproject.toml", '[project]\nname = "outside"\nversion = "3.0.0"\n')
    write(
        root / "pyproject.toml",
        '[tool.uv.workspace]\nmembers = [".."]\n\n[project]\nname = "crawlutron"\nversion = "1.0.0"\n',
    )

    code, output = _emit(monkeypatch, root, tmp_path, release_tag=None)

    assert code == 3
    stderr = capsys.readouterr().err
    assert "must be a relative path inside the repository root" in stderr
    assert "Traceback" not in stderr
    assert not output.exists()


def test_an_empty_member_pattern_names_no_member(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An empty pattern names nothing, so the root is not emitted as a duplicate member."""
    root = stand_up(tmp_path / "repo")
    write(
        root / "pyproject.toml",
        '[tool.uv.workspace]\nmembers = [""]\n\n[project]\nname = "crawlutron"\nversion = "1.0.0"\n',
    )

    code, output = _emit(monkeypatch, root, tmp_path, release_tag=None)

    assert code == 0
    assert [entry["name"] for entry in json.loads(_lines(output)["packages"])] == ["crawlutron"]
    assert capsys.readouterr().out.strip() == "1 package(s) tagged; root=1.0.0; selected=(none)"


def test_a_dot_member_pattern_names_the_root_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A self-referential ``.`` pattern names no member, so the root is emitted once.

    Reverting the self-reference guard to the emptiness-only check appends the root a
    second time: ``packages`` becomes ``["crawlutron", "crawlutron"]`` and the count 2.
    """
    root = stand_up(tmp_path / "repo")
    write(
        root / "pyproject.toml",
        '[tool.uv.workspace]\nmembers = ["."]\n\n[project]\nname = "crawlutron"\nversion = "1.0.0"\n',
    )

    code, output = _emit(monkeypatch, root, tmp_path, release_tag=None)

    assert code == 0
    assert [entry["name"] for entry in json.loads(_lines(output)["packages"])] == ["crawlutron"]
    assert capsys.readouterr().out.strip() == "1 package(s) tagged; root=1.0.0; selected=(none)"


def test_an_absolute_member_pattern_naming_the_root_names_no_member(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An absolute pattern resolving to the root is ignored, not refused.

    Dropping the resolve-equality guard sends this pattern into the absolute refusal,
    so the row reds at exit 3 while the ``.`` row stays green.
    """
    root = stand_up(tmp_path / "repo")
    write(
        root / "pyproject.toml",
        f'[tool.uv.workspace]\nmembers = ["{root}"]\n\n[project]\nname = "crawlutron"\nversion = "1.0.0"\n',
    )

    code, output = _emit(monkeypatch, root, tmp_path, release_tag=None)

    assert code == 0
    assert [entry["name"] for entry in json.loads(_lines(output)["packages"])] == ["crawlutron"]
    assert capsys.readouterr().out.strip() == "1 package(s) tagged; root=1.0.0; selected=(none)"


def test_a_member_pattern_naming_a_directory_is_that_member(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A pattern naming one directory expands to it, not through the glob branch."""
    root = stand_up(tmp_path / "repo")
    write(
        root / "pyproject.toml",
        '[tool.uv.workspace]\nmembers = ["packages/one"]\n\n'
        '[project]\nname = "crawlutron"\nversion = "1.0.0"\n',
    )

    code, output = _emit(monkeypatch, root, tmp_path, release_tag=None)

    assert code == 0
    assert [entry["name"] for entry in json.loads(_lines(output)["packages"])] == ["crawlutron", "one"]
    assert capsys.readouterr().out.strip() == "2 package(s) tagged; root=1.0.0; selected=(none)"


def test_an_unexpected_error_still_crashes_loudly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only the known manifest/tag classes map to exit 3; a bug must not be masked."""
    root = stand_up(tmp_path / "repo")

    def explode(*_args: object) -> None:
        raise ValueError("unexpected programming error")

    monkeypatch.setattr("scripts.release.emit_roster._roster_entries", explode)

    with pytest.raises(ValueError, match="unexpected programming error"):
        _emit(monkeypatch, root, tmp_path)


def test_an_unwritable_github_output_is_an_environment_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An output path that cannot be written exits 2, distinct from the roster codes."""
    root = stand_up(tmp_path / "repo")
    monkeypatch.setenv("RELEASE_TAG", "")
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path))

    code = main(root)

    assert code == 2
    assert "Failed to write GITHUB_OUTPUT" in capsys.readouterr().err


def test_the_module_entry_guard_exits_with_the_emit_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`python -m scripts.release.emit_roster` exits with main's code, not a traceback."""
    output = tmp_path / "github_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setenv("RELEASE_TAG", "")

    with pytest.raises(SystemExit) as exit_info:
        runpy.run_path(str(emit_roster.__file__), run_name="__main__")

    assert exit_info.value.code == 0
    assert output.exists()
