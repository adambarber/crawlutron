"""Stage one member as ``src/`` and score its mutants against a pinned floor.

mutmut 3 names mutants from a top-level ``src`` directory; this workspace keeps
sources under ``packages/*/src``, so the scope is derived from the manifest.
"""

from __future__ import annotations

import argparse
import configparser
import io
import json
import os
import shlex
import shutil
import sys
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path

from scripts.walk_primitives import discovered_files, files_on_disk, read_file_text
from utils.paths import REPO_ROOT, uv_workspace_members, workspace_package_dirs

# Historical measurement: 751/1333 killed in 107s. #2514 did not re-run the probe.
# Floor stays a conservative lower bound, never above a measured score.
SCORE_FLOOR = 50.0
MUTMUT_RUN_ARGS = ("run", "--max-children", "4")
MUTMUT_STATS_ARGS = ("export-cicd-stats",)
STAGING_SOURCE_DIR = "src"
STATS_RELATIVE = Path("mutants") / "mutmut-cicd-stats.json"


def workspace_members(root: Path) -> tuple[Path, ...]:
    """Every member directory the root manifest declares, sorted by path."""
    if not uv_workspace_members(root):
        raise ValueError(f"{root / 'pyproject.toml'}: [tool.uv.workspace] declares no member globs")
    return tuple(sorted(path for member, path in workspace_package_dirs(root).items() if member != "."))


def _source_lines(directory: Path) -> int:
    """Line count of one directory's python sources, read through the door."""
    return sum(len(read_file_text(path).splitlines()) for path in files_on_disk(directory, "*.py"))


def mutation_scope(root: Path) -> tuple[str, str, str]:
    """The smallest member owning both ``src/`` and a ``tests/`` home, as paths.

    A member without its own tests cannot be scored from its own evidence, and the
    smallest source tree keeps the run inside the job's budget.
    """
    candidates = [
        member
        for member in workspace_members(root)
        if files_on_disk(member / "src", "*.py") and files_on_disk(member / "tests", "test_*.py")
    ]
    if not candidates:
        raise ValueError(f"{root}: no workspace member ships both src/ and its own tests/ home")
    chosen = min(candidates, key=lambda member: (_source_lines(member / "src"), member.as_posix()))
    return (
        chosen.relative_to(root).as_posix(),
        (chosen / "src").relative_to(root).as_posix(),
        (chosen / "tests").relative_to(root).as_posix(),
    )


def _mirror(root: Path, staging: Path) -> None:
    """Copy every tracked file into ``staging``: the selected tests read the repo's shape."""
    for source in discovered_files(root, "*"):
        target = staging / source.relative_to(root)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)


def _top_level_entries(directory: Path) -> list[str]:
    """The distinct top-level names under ``directory``, sorted, from its file walk."""
    return sorted({path.relative_to(directory).parts[0] for path in files_on_disk(directory, "*")})


def _mutmut_config(staging: Path, tests: str) -> str:
    """The staged ``[tool.mutmut]`` table: the ``src`` overlay, the selection, the copy set."""
    copy = [
        f"{name}/" if (staging / name).is_dir() else name
        for name in _top_level_entries(staging)
        if name != STAGING_SOURCE_DIR
    ]
    return (
        "\n[tool.mutmut]\n"
        f"source_paths = {json.dumps([STAGING_SOURCE_DIR])}\n"
        f"also_copy = {json.dumps(copy)}\n"
        f"pytest_add_cli_args_test_selection = {json.dumps([tests])}\n"
        'pytest_add_cli_args = ["-p", "no:randomly"]\n'
        f"pytest_add_cli_args_stats_run = {json.dumps(['-q'])}\n"
    )


def _staged_pytest_ini(root: Path, tests: str) -> str:
    """The root pytest.ini's own settings with ``testpaths`` narrowed to the staged tests.

    ``filterwarnings`` relaxes to ``default``; xdist ``-n``/``--dist`` is dropped so
    mutmut's ``--max-children`` is the only parallelism. Marker filter survives."""
    parser = configparser.ConfigParser(interpolation=None)
    parser.read_string(read_file_text(root / "pytest.ini"))
    parser["pytest"]["testpaths"] = tests
    parser["pytest"]["filterwarnings"] = "default"
    addopts = parser["pytest"].get("addopts", "")
    tokens = shlex.split(addopts)
    filtered: list[str] = []
    index = 0
    while index < len(tokens):
        entry = tokens[index]
        if entry == "-n" or entry.startswith("-n"):
            if entry == "-n":
                index += 2
            else:
                index += 1
            continue
        if entry == "--dist" or entry.startswith("--dist="):
            if entry == "--dist":
                index += 2
            else:
                index += 1
            continue
        filtered.append(entry)
        index += 1
    parser["pytest"]["addopts"] = shlex.join(filtered)
    output = io.StringIO()
    parser.write(output)
    return output.getvalue()


def stage(root: Path, scope: tuple[str, str, str]) -> Path:
    """Build the scratch project mutmut can name mutants in; return its root."""
    _member, source, tests = scope
    manifest = root / "pyproject.toml"
    if "[tool.mutmut]" in read_file_text(manifest):
        raise ValueError("the root pyproject.toml already declares [tool.mutmut]; the probe stages its own")
    staging = Path(tempfile.mkdtemp(prefix="crawlutron-mutation-"))
    _mirror(root, staging)
    shutil.copytree(root / source, staging / STAGING_SOURCE_DIR, dirs_exist_ok=True)
    staged_manifest = staging / "pyproject.toml"
    staged_manifest.write_text(
        read_file_text(staged_manifest) + _mutmut_config(staging, tests), encoding="utf-8"
    )
    (staging / "pytest.ini").write_text(_staged_pytest_ini(root, tests), encoding="utf-8")
    return staging


def mutmut_cli(staging: Path, argv: Sequence[str]) -> None:
    """Drive the pinned CLI in-process after entering ``staging``; its config loads at import."""
    previous = Path.cwd()
    os.chdir(staging)
    try:
        for name in [module for module in sys.modules if module.split(".")[0] == "mutmut"]:
            del sys.modules[name]
        from mutmut.__main__ import cli

        cli.main(tuple(argv), standalone_mode=False)
    finally:
        os.chdir(previous)


def run_scope(staging: Path) -> None:
    """Score every mutant in the staged scope; a CLI refusal raises instead of scoring."""
    mutmut_cli(staging, MUTMUT_RUN_ARGS)


def _stats(staging: Path) -> dict[str, object]:
    """Export and read mutmut's CI stats; a missing file is a failed probe, not a score."""
    mutmut_cli(staging, MUTMUT_STATS_ARGS)
    path = staging / STATS_RELATIVE
    if not path.is_file():
        raise FileNotFoundError(f"mutmut wrote no stats file at {path}")
    data = json.loads(read_file_text(path))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: stats are not a JSON object")
    return data


def _count(stats: Mapping[str, object], key: str) -> int:
    value = stats.get(key)
    if not isinstance(value, int):
        raise ValueError(f"mutation stats carry no integer {key!r}: {stats}")
    return value


def considered_mutants(stats: Mapping[str, object]) -> int:
    """Mutants the selected tests could ever see: total minus uncovered and skipped."""
    return _count(stats, "total") - _count(stats, "no_tests") - _count(stats, "skipped")


def score(stats: Mapping[str, object]) -> float:
    """Killed mutants over the tested denominator: killed / (total - no_tests - skipped).

    Against mutmut's (killed + timeout) / (total - skipped): stricter on timeouts, more lenient on uncovered.
    (Measured 56.34 here vs mutmut's 51.58 on the same stats.)
    """
    considered = considered_mutants(stats)
    if considered <= 0:
        raise ValueError(f"mutation stats describe no testable mutant: {stats}")
    return round(100.0 * _count(stats, "killed") / considered, 2)


def _summary(stats: Mapping[str, object], measured: float) -> str:
    """One line: the score, the counts behind it, and the floor it is judged by."""
    timeouts = stats.get("timeout")
    timeout_text = f"{timeouts} timeouts" if isinstance(timeouts, int) else "timeouts unrecorded"
    killed = stats["killed"]
    uncovered = stats["no_tests"]
    return (
        f"mutation score {measured:.2f}: {killed} killed of {considered_mutants(stats)} considered "
        f"({stats['total']} total, {uncovered} uncovered, {timeout_text}; floor {SCORE_FLOOR:.2f})"
    )


def _verdict(measured: float) -> int:
    """The job's verdict: below the floor is a failure that names the floor."""
    if measured < SCORE_FLOOR:
        print(f"mutation score {measured:.2f} is below the floor {SCORE_FLOOR:.2f}", file=sys.stderr)
        return 1
    return 0


def _measured(staging: Path) -> int:
    """Run, read the stats, print the measurement and return the verdict exit code."""
    try:
        run_scope(staging)
    except (SystemExit, RuntimeError) as failure:
        print(f"mutmut run failed: {failure}; no score was measured", file=sys.stderr)
        return 1
    try:
        stats = _stats(staging)
    except Exception as failure:  # any CLI refusal or unreadable stats is a failed probe
        print(f"mutmut stats export failed: {failure}; no score was measured", file=sys.stderr)
        return 1
    try:
        measured = score(stats)
    except ValueError as failure:
        print(f"mutmut stats rejected: {failure}; no score was measured", file=sys.stderr)
        return 1
    print(_summary(stats, measured))
    return _verdict(measured)


def _parser() -> argparse.ArgumentParser:
    """The probe's one flag: keep the staging copy for inspection."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--keep", action="store_true", help="leave the staging copy on disk")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    root = Path(REPO_ROOT)
    scope = mutation_scope(root)
    member, source, tests = scope
    print(f"mutation scope: {member} ({source}; tests {tests})")
    staging = stage(root, scope)
    try:
        return _measured(staging)
    finally:
        if not args.keep:
            shutil.rmtree(staging, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
