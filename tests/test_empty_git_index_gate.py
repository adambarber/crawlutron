"""A gate chain must refuse to judge a tree whose git index enumerates nothing.

Every hook carries a ``files:`` trigger and no filenames, so ``git read-tree
--empty`` skips them all and the commit exits 0 having run no gate at all (#1876).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts import git_files, index_gate
from scripts.executables import GIT, require_executable
from tests import _walk_primitives
from tests._ci_contract import CONFIG_PATH, ENFORCEMENT_TRIGGER_PATTERN, _entry, _field, _hook_blocks
from tests._release_git import git_env
from tests._subprocess_helpers import run_cmd
from tests._walk_primitives import discovered_files

_GIT_ENV = git_env()
INDEX_HOOK_ID = "index"


def _git(repo: Path, *args: str) -> None:
    """Run one git command in ``repo``, refusing a non-zero exit."""
    identity = ("-c", "user.name=gate", "-c", "user.email=gate@example.invalid")
    completed = run_cmd([require_executable(GIT), *identity, *args], cwd=repo, env=_GIT_ENV)
    assert completed.returncode == 0, completed.stderr


def _repository(tmp_path: Path, files: dict[str, str]) -> Path:
    """A scratch repository holding ``files``, tracked and committed."""
    repo = tmp_path / "tree"
    repo.mkdir()
    _git(repo, "init", "-q")
    for name, body in files.items():
        target = repo / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "seed")
    return repo


def test_discovered_files_refuses_an_emptied_index_naming_it(tmp_path: Path) -> None:
    """Kills the silent-empty mutant: ``git read-tree --empty`` used to read as
    'this tree has no matching files', so every gate scanned nothing."""
    repo = _repository(tmp_path, {"alpha.py": "x = 1\n"})
    _git(repo, "read-tree", "--empty")
    with pytest.raises(RuntimeError, match="git index"):
        discovered_files(repo, "*.py")


def test_discovered_files_stays_quiet_when_the_pathspec_tracks_nothing(tmp_path: Path) -> None:
    """Kills the over-broad mutant: a root-only pathspec against a nested match tracks
    nothing while the index is populated, which is a real empty answer, not a broken index."""
    repo = _repository(tmp_path, {"docs/Dockerfile": "FROM scratch\n"})
    assert discovered_files(repo, "Dockerfile") == ()


def test_discovered_files_returns_empty_quietly_when_nothing_matches(tmp_path: Path) -> None:
    """Kills the over-refusal mutant: a tree with no ``*.py`` at all is an empty
    result, not a broken index."""
    repo = _repository(tmp_path, {"alpha.md": "# doc\n"})
    assert discovered_files(repo, "*.py") == ()


def test_discovered_files_lists_tracked_files_under_a_full_index(tmp_path: Path) -> None:
    """The ordinary path must stay quiet and unchanged."""
    repo = _repository(tmp_path, {"alpha.py": "", "beta.py": ""})
    assert discovered_files(repo, "*.py") == (repo / "alpha.py", repo / "beta.py")


def test_discovered_files_stays_quiet_for_a_partial_commit_index(tmp_path: Path) -> None:
    """Kills the false-positive mutant: a partial commit hands the hook a temporary
    index with a FEW entries, so a subset is legitimate and must never raise."""
    repo = _repository(tmp_path, {"alpha.py": ""})
    (repo / "extra.py").write_text("", encoding="utf-8")
    assert discovered_files(repo, "*.py") == (repo / "alpha.py",)


def test_discovered_files_falls_back_to_the_walk_when_git_cannot_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The no-git fallback is unchanged: an unanswerable git still walks the tree."""
    repo = _repository(tmp_path, {"alpha.py": ""})
    monkeypatch.setattr(_walk_primitives, "run_git", lambda *args, **kwargs: None)
    assert discovered_files(repo, "*.py") == (repo / "alpha.py",)


def test_the_index_gate_refuses_an_empty_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """Kills the always-pass mutant: the gate must exit non-zero and name the index."""
    repo = _repository(tmp_path, {"alpha.py": ""})
    _git(repo, "read-tree", "--empty")
    monkeypatch.setattr(git_files, "REPO_ROOT", repo)
    assert index_gate.main() == 1
    err = capsys.readouterr().err
    assert "EMPTY" in err, err
    assert "git ls-files" in err, err


def test_the_index_gate_passes_a_populated_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """The ordinary path writes nothing to stderr and exits 0."""
    repo = _repository(tmp_path, {"alpha.py": ""})
    monkeypatch.setattr(git_files, "REPO_ROOT", repo)
    assert index_gate.main() == 0
    assert capsys.readouterr().err == ""


def test_the_index_gate_fails_when_git_cannot_answer(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """Kills the conflated-diagnosis mutant: an unreadable index is not an EMPTY
    index, and neither may be silent."""
    monkeypatch.setattr(index_gate, "run_git", lambda *args, **kwargs: None)
    assert index_gate.main() == 1
    err = capsys.readouterr().err
    assert "cannot read" in err, err
    assert "EMPTY" not in err, err


def test_the_index_gate_passes_on_this_repository() -> None:
    """A real working tree carries a populated index, so the gate stays quiet here."""
    assert index_gate.main() == 0


def test_the_index_hook_is_always_run_and_runs_the_gate() -> None:
    """Kills the drop-always-run mutant: without it the hook is skipped whenever no
    filename matches, which is exactly the state it exists to refuse."""
    hooks = _hook_blocks(CONFIG_PATH.read_text(encoding="utf-8"))
    found = [block for hook_id, block in hooks if hook_id == INDEX_HOOK_ID]
    assert len(found) == 1, f"exactly one {INDEX_HOOK_ID} hook required, found {len(found)}"
    block = found[0]
    assert block["always_run"] is True, "the empty-index gate must run with no filenames"
    assert block["pass_filenames"] is False, "the gate judges the index, not a filename list"
    assert _field(block, "files") == ENFORCEMENT_TRIGGER_PATTERN
    assert "scripts.index_gate" in _entry(block)
    assert [hook_id for hook_id, _ in hooks].index(INDEX_HOOK_ID) == 0, "it must precede every hook"
