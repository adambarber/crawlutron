"""Raw byte encoding boundary and real-CLI rows for the own-code diff guard."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import coverage_own_diff
from scripts.git_files import run_git
from tests._coverage_contract import run_coverage_probe as _probe
from tests._coverage_repo import git_output as _git
from tests._coverage_repo import write_text as _write
from tests._subprocess_helpers import run_cmd
from tests.chokepoint_paths import REPO_ROOT
from utils.paths import file_bytes

_SUCCESS_ONE = "own-diff coverage: 1 touched own-code file(s), 1 changed line(s), 0 uncovered\n"
_RAW_BYTE_REFUSAL = (
    "own-diff coverage: malformed git diff: invalid UTF-8 in git diff: "
    "'utf-8' codec can't decode byte 0xff in position 0: invalid start byte\n"
)
_REAL_PATH_REFUSAL = (
    "own-diff coverage: malformed git diff: invalid UTF-8 in git diff: "
    "'utf-8' codec can't decode byte 0xff in position 19: invalid start byte\n"
)
_BASE_REFUSAL = "own-diff coverage: cannot resolve base ref 'base'\n"


def _git_bytes(root: Path, *args: str, input_bytes: bytes | None = None) -> bytes:
    output = run_git(*args, root=root, input=input_bytes)
    assert output is not None
    return output


def _base_repo(base_dir: Path) -> tuple[Path, str]:
    root = base_dir / "raw-repo"
    root.mkdir(parents=True)
    _git(root, "init", "-q")
    _git(root, "config", "user.name", "Own Diff")
    _git(root, "config", "user.email", "own-diff@example.invalid")
    _write(root / "packages/core/pyproject.toml", '[project]\nname = "raw-core"\nversion = "0.1.0"\n')
    _write(root / "packages/core/mod.py", "VALUE = 1\n")
    _write(
        root / "pyproject.toml",
        '[tool.uv.workspace]\nmembers = ["packages/*"]\n\n[tool.coverage.run]\nrelative_files = true\n',
    )
    _write(root / "utils/__init__.py", "")
    _write(root / "utils/mod.py", "VALUE = 1\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "base")
    return root, _git(root, "rev-parse", "HEAD").decode("utf-8").strip()


def _commit_with_raw_path(root: Path, base: str) -> bytes:
    blob = _git_bytes(root, "hash-object", "-w", "--stdin", input_bytes=b"VALUE = 2\n").decode().strip()
    base_tree = _git(root, "rev-parse", f"{base}^{{tree}}").decode().strip()
    utils_sha: str | None = None
    parsed: list[tuple[bytes, bytes]] = []
    for entry in _git_bytes(root, "ls-tree", "-z", base_tree).split(b"\x00"):
        if not entry:
            continue
        meta, name = entry.split(b"\t", 1)
        parsed.append((meta, name))
        if name == b"utils":
            utils_sha = meta.split()[-1].decode("utf-8")
    assert utils_sha is not None
    utils_entries = _git_bytes(root, "ls-tree", "-z", utils_sha)
    raw_entry = b"100644 blob " + blob.encode() + b"\t\xff.py\x00"
    new_utils = _git_bytes(root, "mktree", "-z", input_bytes=utils_entries + raw_entry).decode().strip()
    root_entries = b"".join(
        b"040000 tree " + new_utils.encode() + b"\tutils\x00"
        if name == b"utils"
        else meta + b"\t" + name + b"\x00"
        for meta, name in parsed
    )
    root_tree = _git_bytes(root, "mktree", "-z", input_bytes=root_entries).decode().strip()
    commit = _git_bytes(root, "commit-tree", root_tree, "-p", base, "-m", "head").decode().strip()
    _git(root, "update-ref", "HEAD", commit)
    raw_diff = _git_bytes(
        root,
        "-c",
        "core.quotePath=false",
        "diff",
        "--unified=0",
        "--no-color",
        "--no-ext-diff",
        "--no-textconv",
        "--src-prefix=a/",
        "--dst-prefix=b/",
        base,
        "HEAD",
        "--",
        "utils",
    )
    assert raw_diff.index(b"\xff") == 19
    return raw_diff


def _install_fake_git(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, emit_arg: str, payload: str
) -> None:
    real_git = shutil.which("git")
    assert real_git is not None
    bin_dir = tmp_path / "fake-bin"
    bin_dir.mkdir(exist_ok=True)
    fake = bin_dir / "git"
    script = (
        "#!/bin/sh\n"
        'for arg in "$@"; do\n'
        f'  if [ "$arg" = {shlex.quote(emit_arg)} ]; then\n'
        f"    {payload}\n"
        "    exit 0\n"
        "  fi\n"
        "done\n"
        f'exec {shlex.quote(real_git)} "$@"\n'
    )
    _write(fake, script)
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")


def _assert_main_refusal(root: Path, base: str, capsys: pytest.CaptureFixture[str], expected: str) -> None:
    capsys.readouterr()
    assert coverage_own_diff.main(["--root", str(root), "--base", base]) == 1
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", expected)


def test_fake_git_raw_byte_diff_returns_exact_malformed_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills M-DIFF-DECODE-CONVERSION and M-DIFF-DECODE-OUTSIDE-TRY on the diff door."""
    root, base = _base_repo(tmp_path)
    _install_fake_git(monkeypatch, tmp_path, emit_arg="diff", payload="printf '\\377'")
    _assert_main_refusal(root, base, capsys, _RAW_BYTE_REFUSAL)


def test_real_git_mktree_non_utf8_path_returns_exact_malformed_refusal(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills M-DIFF-DECODE-CONVERSION and M-DIFF-DECODE-OUTSIDE-TRY at the real git byte seam."""
    root, base = _base_repo(tmp_path)
    _commit_with_raw_path(root, base)
    _assert_main_refusal(root, base, capsys, _REAL_PATH_REFUSAL)


def test_cli_subprocess_refuses_non_utf8_path_without_traceback(tmp_path: Path) -> None:
    """Kills a mutant that lets UnicodeDecodeError escape as a CLI traceback."""
    root, base = _base_repo(tmp_path)
    _commit_with_raw_path(root, base)
    proc = run_cmd(
        [sys.executable, "-m", "scripts.coverage_own_diff", "--root", str(root), "--base", base],
        cwd=REPO_ROOT,
        env={**os.environ, "PYTHONPATH": str(REPO_ROOT)},
    )
    assert proc.returncode == 1
    assert proc.stdout == ""
    assert proc.stderr == _REAL_PATH_REFUSAL
    assert "Traceback" not in proc.stderr
    assert "UnicodeDecodeError" not in proc.stderr
    assert "malformed" in proc.stderr


def test_fake_git_raw_byte_merge_base_returns_exact_base_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills mutant M-DIFF-BASE-DECODE: a non-UTF-8 merge-base answer is an unresolvable base."""
    root, _base = _base_repo(tmp_path)
    _install_fake_git(monkeypatch, tmp_path, emit_arg="merge-base", payload="printf '\\377'")
    _assert_main_refusal(root, "base", capsys, _BASE_REFUSAL)


def test_base_repo_sets_hermetic_repo_local_identity_for_commit_tree(tmp_path: Path) -> None:
    """Kills mutant P0-1: inline-only identity leaves hermetic commit-tree without an author."""
    root, base = _base_repo(tmp_path)
    assert _git(root, "config", "--local", "--get", "user.name").decode().strip() == "Own Diff"
    assert _git(root, "config", "--local", "--get", "user.email").decode().strip() == (
        "own-diff@example.invalid"
    )
    tree = _git(root, "rev-parse", f"{base}^{{tree}}").decode().strip()
    commit = _git_bytes(root, "commit-tree", tree, "-p", base, "-m", "identity-probe").decode().strip()
    assert len(commit) == 40


def _coverage_repo(base_dir: Path) -> tuple[Path, str]:
    """A base commit plus one changed own-code line ready for coverage probes."""
    root, base = _base_repo(base_dir)
    _write(root / "utils/mod.py", "VALUE = 1\nOTHER = 2\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "head")
    return root, base


def _cli(root: Path, base: str, cwd: Path, coverage_file: str) -> subprocess.CompletedProcess[str]:
    return run_cmd(
        [
            sys.executable,
            "-m",
            "scripts.coverage_own_diff",
            "--root",
            str(root),
            "--base",
            base,
            "--coverage-file",
            coverage_file,
        ],
        cwd=cwd,
        env={**os.environ, "PYTHONPATH": str(REPO_ROOT)},
    )


def _unchanged(paths: list[Path], before: dict[Path, bytes]) -> None:
    assert {path: file_bytes(path) for path in paths} == before


def test_cli_caller_relative_coverage_file_wins_over_root_same_name(tmp_path: Path) -> None:
    """Kills mutant M-COV-FILE-REVERT: a relative override anchors at the caller, not root."""
    root, base = _coverage_repo(tmp_path)
    caller = tmp_path / "caller"
    caller.mkdir()
    caller_data = caller / "same.coverage"
    root_data = root / "same.coverage"
    _probe(root, "import utils.mod\n", data_file=caller_data)
    _probe(root, "pass\n", data_file=root_data)
    watched = [root / "pyproject.toml", root / "utils/mod.py", root_data, caller_data]
    before = {path: file_bytes(path) for path in watched}
    proc = _cli(root, base, caller, "same.coverage")
    assert proc.returncode == 0
    assert proc.stdout == _SUCCESS_ONE
    assert proc.stderr == ""
    _unchanged(watched, before)


def test_cli_caller_relative_missing_coverage_file_refuses_absolute(tmp_path: Path) -> None:
    """Kills mutant M-COV-FILE-REVERT: a missing caller-relative override names its absolute path."""
    root, base = _coverage_repo(tmp_path)
    caller = tmp_path / "caller"
    caller.mkdir()
    before = {path: file_bytes(path) for path in (root / "pyproject.toml", root / "utils/mod.py")}
    proc = _cli(root, base, caller, "absent.coverage")
    assert proc.returncode == 1
    assert proc.stdout == ""
    assert proc.stderr == (
        f"own-diff coverage: coverage data is missing at {caller.resolve() / 'absent.coverage'}\n"
    )
    _unchanged(list(before), before)


def test_cli_root_relative_coverage_file_spelling_reads_root_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A relative override from the root cwd resolves to the root file with exact output."""
    root, base = _coverage_repo(tmp_path)
    caller = tmp_path / "caller"
    caller.mkdir()
    root_data = root / "same.coverage"
    _probe(root, "import utils.mod\n", data_file=root_data)
    _probe(root, "pass\n", data_file=caller / "same.coverage")
    before = {path: file_bytes(path) for path in (root / "pyproject.toml", root_data)}
    monkeypatch.chdir(root)
    capsys.readouterr()
    code = coverage_own_diff.main(["--root", str(root), "--base", base, "--coverage-file", "same.coverage"])
    captured = capsys.readouterr()
    assert (code, captured.out, captured.err) == (0, _SUCCESS_ONE, "")
    _unchanged([root / "pyproject.toml", root_data], before)
