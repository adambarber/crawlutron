"""Replay the tree one release ahead: a verdict that needs the served version to be a literal cannot hide.

The matrix is FAILURE_MATRIX, printed by ``--matrix``; the files it runs are the AST's alone.
No replay writes to the tree it checks: the tree's ``git status`` is compared before and after.
"""

from __future__ import annotations

import importlib.metadata
import json
import os
import re
import shlex
import shutil
import sys
import tempfile
import traceback
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from scripts import render_release_pins
from scripts.release._common import _run
from scripts.release._replay_report import DESTINATION_ENV, REPORT_MODULE
from scripts.release._replay_selection import selected_files
from scripts.walk_primitives import discovered_files, read_file_text
from utils.git import run_git
from utils.paths import (
    REPO_ROOT,
    import_roots,
    member_src_roots,
    workspace_package_dirs,
    workspace_project,
)

EXIT_OK = 0
EXIT_DEFECT = 1
EXIT_CRASH = 2

#: The version a tree ships, and one position of it to move when a release is replayed.
SEMVER = re.compile(r"(\d+)\.(\d+)\.(\d+)(?:[a-z]+\d*)?")
#: How each replay step numbers the next release: the position to advance, then zero the rest.
STEPS: Mapping[str, int] = {"next-minor": 1, "next-major": 0}

#: The ``[project] version`` row of a manifest, and the ``__version__`` fallback some packages carry.
MANIFEST_ROW = re.compile(r'^(version\s*=\s*)"([^"]*)"\s*$')
FALLBACK_ROW = re.compile(r'^(__version__\s*=\s*)"[^"]*"(.*)$')
LOCK_NAME_ROW = re.compile(r'^name = "([^"]*)"$')

#: Runner exit codes that are not a verdict: no tests collected, a usage error, or the run itself broke.
NOT_A_VERDICT = frozenset({2, 3, 4, 5})

#: Never copied at any depth: the vcs, the venv, and the caches every tool rebuilds.
DEEP_EXCLUDES = frozenset(
    {
        ".git",
        ".venv",
        "node_modules",
        "dist",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".hardstand",
        ".cortexkit",
        ".dynamic-task-debug",
    }
)
#: Never copied at the tree root only: gitignore entries anchored with ``/``, so a directory of
#: the same name deeper down (a vendored ``actions/cache`` snapshot) is still part of the copy.
ROOT_EXCLUDES = frozenset({"cache", "logs", "tmp", "htmlcov", "coverage_reports", "codeql-db"})

#: What must red, what must stay quiet, and the crash a reader must not mistake for a verdict.
FAILURE_MATRIX: tuple[tuple[str, str], ...] = (
    (
        "red",
        "a test that passes while VERSION is a literal 0.7.0 and fails replayed at 0.8.0: "
        "'version replay: <path>::<test> fails at 0.8.0 but passes at 0.7.0', exit 1",
    ),
    (
        "quiet",
        "a tmp_path fixture literal (tests/test_render_release_pins.py:22,"
        " tests/release/test_install_graph.py:60) and any literal compared against a live read:"
        " same verdict at both versions",
    ),
    (
        "distinguish",
        "a copy that will not build prints 'version replay: the scratch copy could not be built at <version>'"
        " and exits 2; only a real verdict prints the red line above, and only that line exits 1",
    ),
)


def bumped(version: str, step: str) -> str:
    """The version one release ahead of ``version``: the next minor, or the next major."""
    matched = SEMVER.fullmatch(version)
    if matched is None:
        raise ValueError(f"{version!r} is not a released version this replay can step")
    if step not in STEPS:
        raise ValueError(f"{step!r} is not a replay step; use one of {sorted(STEPS)}")
    numbers = [int(part) for part in matched.groups()]
    position = STEPS[step]
    numbers[position] += 1
    for index in range(position + 1, len(numbers)):
        numbers[index] = 0
    return ".".join(str(number) for number in numbers)


def _ships(tree: Path, name: str) -> Path:
    """The workspace member directory that ships import package ``name``."""
    for relative in import_roots(tree):
        if Path(relative).name != name:
            continue
        for candidate in (tree / relative).parents:
            if (candidate / "pyproject.toml").is_file():
                return candidate
    raise RuntimeError(f"no workspace member of {tree} ships the import package {name!r}")


def current_version(root: Path) -> str:
    """The version the tree ships: the member importing ``crawlutron``, else the root project."""
    try:
        return str(workspace_project(_ships(root, "crawlutron"))["version"])
    except RuntimeError:
        return str(workspace_project(root)["version"])


def mirror(source: Path, destination: Path) -> None:
    """Copy ``source`` to ``destination``, leaving the vcs, caches, build output and venv behind."""
    if destination.exists():
        shutil.rmtree(destination)
    shutil.copytree(source, destination, symlinks=True, ignore=_mirror_ignore(source))


def _mirror_ignore(source: Path) -> Callable[[str, list[str]], list[str]]:
    """The copy's exclusion rule: deep caches by name, root-anchored gitignore entries at the root."""
    root = source.resolve()

    def ignored(directory: str, names: list[str]) -> list[str]:
        skipped = DEEP_EXCLUDES | (ROOT_EXCLUDES if Path(directory).resolve() == root else frozenset())
        return [name for name in names if name in skipped]

    return ignored


def _replace_value(lines: list[str], index: int, line: str, matched: re.Match[str], version: str) -> None:
    """Rewrite one matched version row in place, keeping whatever newline it had."""
    ending = "\n" if line.endswith("\n") else ""
    lines[index] = f'{matched.group(1)}"{version}"{ending}'


def _rewrite_rows(path: Path, row: re.Pattern[str], section: str | None, version: str) -> None:
    """Rewrite ``row``'s quoted value under one section header, or module-wide when it is None."""
    lines = read_file_text(path).splitlines(keepends=True)
    heading = section is None
    for index, line in enumerate(lines):
        if line.startswith("["):
            heading = section is not None and line.strip() == section
            continue
        if heading and (matched := row.match(line.rstrip("\n"))):
            _replace_value(lines, index, line, matched, version)
    path.write_text("".join(lines), encoding="utf-8")


def _rewrite_lock_versions(lock: Path, version: str) -> None:
    """Rewrite the lock entry of every workspace member, as the re-lock a release PR carries does."""
    members = {str(workspace_project(dir)["name"]) for dir in workspace_package_dirs(lock.parent).values()}
    lines = read_file_text(lock).splitlines(keepends=True)
    name = ""
    for index, line in enumerate(lines):
        if line.startswith("["):
            name = ""
        elif (found := LOCK_NAME_ROW.match(line.rstrip("\n"))) and found.group(1) in members:
            name = found.group(1)
        elif name and (matched := MANIFEST_ROW.match(line.rstrip("\n"))):
            _replace_value(lines, index, line, matched, version)
    lock.write_text("".join(lines), encoding="utf-8")


def rewrite_versions(root: Path, version: str) -> None:
    """Rewrite every version row, then render the pins the way the release PR does.

    A replay that skipped the repo's own render would judge a tree no release ships.
    """
    for directory in workspace_package_dirs(root).values():
        _rewrite_rows(directory / "pyproject.toml", MANIFEST_ROW, "[project]", version)
    manifest = root / ".release-please-manifest.json"
    entries = json.loads(read_file_text(manifest))
    manifest.write_text(json.dumps({path: version for path in entries}, indent=2) + "\n", encoding="utf-8")
    if (lock := root / "uv.lock").is_file():
        _rewrite_lock_versions(lock, version)
    for fallback in discovered_files(root, "**/_version.py"):
        _rewrite_rows(fallback, FALLBACK_ROW, None, version)
    if (root / "release-please-config.json").is_file():
        render_release_pins.render(root)


def committed(tree: Path) -> None:
    """Give the copy its own one-commit repository, so a gate that reads git history judges this tree."""
    for step in (("init", "-q"), ("add", "-A")):
        if run_git(*step, root=tree) is None:
            raise RuntimeError(f"the copy could not be built: git {step[0]} failed in {tree}")
    ident = ("-c", "user.name=version replay", "-c", "user.email=replay@example.invalid")
    if run_git(*ident, "commit", "-q", "-m", "version replay", root=tree) is None:
        raise RuntimeError(f"the copy could not be built: git commit failed in {tree}")


def shadow_metadata(tree: Path, version: str, destination: Path) -> Path:
    """A metadata root serving ``version`` for every workspace distribution, ahead of the installed ones.

    ``crawlutron.__version__`` is read from the installed distribution, so a bumped manifest alone
    changes nothing a test can see; this root is what makes the replay a replay of a release.
    """
    names = {str(workspace_project(dir)["name"]) for dir in workspace_package_dirs(tree).values()}
    destination.mkdir(parents=True, exist_ok=True)
    for distribution in importlib.metadata.distributions():
        name = distribution.metadata["Name"]
        if name in names:
            entry = destination / f"{name.replace('-', '_')}-{version}.dist-info"
            entry.mkdir()
            (entry / "METADATA").write_text(
                f"Metadata-Version: 2.5\nName: {name}\nVersion: {version}\n", encoding="utf-8"
            )
    return destination


def addopts_override(root: Path) -> list[str]:
    """The live ``pytest.ini`` addopts without its parallelism, as the ``-o`` override a replay runs.

    The ini's own addopts apply to any run started in the copy, so the replay has to replace
    them: one worker, because a replay is a subset and never a second battery.
    """
    options: list[str] = []
    ini = root / "pytest.ini"
    if ini.is_file():
        for line in read_file_text(ini).splitlines():
            if line.startswith("addopts"):
                options = shlex.split(line.partition("=")[2])
                break
    kept: list[str] = []
    skip = 0
    for option in options:
        if skip:
            skip = 0
        elif option in {"-n", "--numprocesses", "--dist"}:
            skip = 1
        elif not option.startswith(("-n", "--numprocesses", "--dist")):
            kept.append(option)
    return ["-o", f"addopts={shlex.join(kept)}"]


def run_subset(tree: Path, relatives: Sequence[str], metadata: Path, report: Path) -> int:
    """Run ``relatives`` inside ``tree`` against the shadowed metadata and return the runner's exit code."""
    search = [str(tree)] + [str(source) for source in member_src_roots(tree)]
    environment = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", ""),
        "TMPDIR": os.environ.get("TMPDIR", ""),
        "LANG": "C.UTF-8",
        "PYTHONPATH": os.pathsep.join([str(metadata), *search]),
        "PYTHONDONTWRITEBYTECODE": "1",
        DESTINATION_ENV: str(report),
    }
    command = [
        sys.executable,
        "-m",
        "pytest",
        "-q",
        "-p",
        "no:cacheprovider",
        "-p",
        REPORT_MODULE,
        *addopts_override(tree),
        *relatives,
    ]
    completed = _run(command, capture=True, cwd=tree, env=environment)
    (tree / "replay.log").write_text(completed.stdout + completed.stderr, encoding="utf-8")
    return completed.returncode


def read_report(report: Path, version: str) -> Mapping[str, str]:
    """One run's verdicts per test; a missing report or a failed collector means the copy will not build."""
    if not report.is_file():
        raise RuntimeError(f"the scratch copy could not be built at {version}: no report was written")
    document = json.loads(read_file_text(report))
    errors = tuple(sorted(set(document.get("errors", ()))))
    if errors:
        raise RuntimeError(f"the copy could not be built at {version}: {list(errors)} will not collect")
    return document.get("verdicts", {})


def defects(
    baseline: Mapping[str, str], replayed: Mapping[str, str], version: str, current: str
) -> tuple[str, ...]:
    """The tests the bump changed: green at ``current`` and red at the replayed release."""
    lines: list[str] = []
    for test, status in sorted(baseline.items()):
        if status != "passed":
            continue
        now = replayed.get(test)
        if now is None:
            raise RuntimeError(f"the copy could not be built at {version}: {test} has no verdict")
        if now != "passed":
            lines.append(f"version replay: {test} fails at {version} but passes at {current}")
    return tuple(lines)


def uncommitted(root: Path) -> str:
    """The tree's own ``git status --porcelain``: the proof a replay left the tree alone."""
    listing = run_git("status", "--porcelain", root=root)
    if listing is None:
        raise RuntimeError("cannot read the tree's git status, so a replay cannot be proven read-only")
    return listing.decode()


def _run_replay(root: Path, scratch: Path, steps: Sequence[str], keep: bool) -> int:
    """Replay every step, naming each defect, and prove the checked tree was never written to."""
    before = uncommitted(root)
    current = current_version(root)
    files = selected_files(root)
    relatives = [path.relative_to(root).as_posix() for path in files]
    print(f"version replay: scratch={scratch}{'' if keep else ' (removed after the run, --keep to inspect)'}")
    print(f"version replay: current={current} steps={list(steps)} selected={len(files)} files")
    for path, lines in files.items():
        print(f"version replay: selected {path.as_posix()} literals={list(lines)}")
    baseline_tree = scratch / "baseline"
    mirror(root, baseline_tree)
    committed(baseline_tree)
    report = scratch / "report-baseline.json"
    metadata = shadow_metadata(baseline_tree, current, scratch / "metadata-baseline")
    code = run_subset(baseline_tree, relatives, metadata, report)
    if code in NOT_A_VERDICT:
        raise RuntimeError(f"the scratch copy could not be built at {current}: pytest exited {code}")
    baseline = read_report(report, current)
    not_green = sorted(test for test, status in baseline.items() if status != "passed")
    if not_green:
        print(f"version replay: the baseline at {current} is not green ({len(not_green)}): {not_green[:5]}")
        return EXIT_CRASH
    print(f"version replay: baseline at {current} green across {len(baseline)} tests")
    found: list[str] = []
    replayed: list[str] = []
    for step in steps:
        version = bumped(current, step)
        replayed.append(version)
        found.extend(defects(baseline, _replay_one(root, scratch, version, relatives), version, current))
    after = uncommitted(root)
    if after != before:
        print(f"version replay: the replay wrote to the tree it checks: {after.splitlines()[:5]}")
        return EXIT_CRASH
    for line in found:
        print(line)
    if found:
        return EXIT_DEFECT
    print(f"version replay: quiet at {', '.join(replayed)}")
    return EXIT_OK


def _replay_one(root: Path, scratch: Path, version: str, relatives: Sequence[str]) -> Mapping[str, str]:
    """Copy, rewrite and run once at ``version``; a runner that never reported is a crash, not a verdict."""
    tree = scratch / f"tree-{version}"
    mirror(root, tree)
    rewrite_versions(tree, version)
    committed(tree)
    metadata = shadow_metadata(tree, version, scratch / f"metadata-{version}")
    report = scratch / f"report-{version}.json"
    code = run_subset(tree, relatives, metadata, report)
    if code in NOT_A_VERDICT:
        raise RuntimeError(f"the scratch copy could not be built at {version}: pytest exited {code}")
    return read_report(report, version)


def _selected_relative(root: Path) -> tuple[str, ...]:
    """The AST-selected files, as paths under ``root``, in the order the selection named them."""
    return tuple(path.relative_to(root).as_posix() for path in selected_files(root))


def main(argv: Sequence[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if "--matrix" in arguments:
        for verdict, line in FAILURE_MATRIX:
            print(f"{verdict}: {line}")
        return EXIT_OK
    root = REPO_ROOT if "--root" not in arguments else Path(arguments[arguments.index("--root") + 1])
    steps = [step for step in STEPS if step in arguments] or list(STEPS)
    keep = "--keep" in arguments
    scratch = Path(tempfile.mkdtemp(prefix="version-replay-"))
    try:
        return _run_replay(root, scratch, steps, keep)
    except RuntimeError as crash:
        print(f"version replay: {crash}")
        return EXIT_CRASH
    except Exception as unjudged:
        traceback.print_exc()
        print(f"version replay: the replay could not be judged: {type(unjudged).__name__}: {unjudged}")
        return EXIT_CRASH
    finally:
        if not keep:
            shutil.rmtree(scratch, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
