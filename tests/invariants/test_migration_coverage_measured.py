"""Migrations are measured line by line: executed lines count, the rest do not.

The measured source list is the coverage door's own `--cov` list, so dropping
the migrations path from the door reds these rows.
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import sys

from tests._coverage_contract import (
    action_coverage_flags,
    derived_flags,
    derived_sources,
    makefile_coverage_flags,
)
from tests._subprocess_helpers import run_cmd
from tests._walk_primitives import discovered_files, member_src_roots
from tests.chokepoint_paths import REPO_ROOT
from utils.paths import yoyo_migration_dirs

_MIGRATIONS = yoyo_migration_dirs()[0]
_TEST_MIGRATIONS = REPO_ROOT / "tests/test_migrations.py"
_COV_FLAG = re.compile(r"--cov=([^\s]+)")

_MEASURE_CODE = (
    "import coverage, json, os, tempfile\n"
    "from pathlib import Path\n"
    'sources = json.loads(os.environ["CRAWLUTRON_DOOR_COV_SOURCES"])\n'
    "cov = coverage.Coverage(config_file=True, source=sources, "
    'data_file=tempfile.mktemp(suffix=".cov", dir="/tmp"))\n'
    "cov.start()\n"
    "from crawlutron.storage.migrations.runner import migrate_store\n"
    "from crawlutron.storage.migrations.manifest import StoreSchema\n"
    "for schema in (StoreSchema.CRAWL_JOBS, StoreSchema.RESULTS):\n"
    '    migrate_store(tempfile.mktemp(suffix=".db"), schema)\n'
    "cov.stop()\n"
    'root = Path(os.environ["CRAWLUTRON_MIGRATIONS_ROOT"]).resolve()\n'
    "measured = {}\n"
    'for m in sorted(root.glob("00*.py")):\n'
    "    _, statements, excluded, missing, _ = cov.analysis2(str(m))\n"
    "    executable = [s for s in statements if s not in excluded]\n"
    "    measured[m.name] = [len(executable) - len(missing), len(executable)]\n"
    "print(json.dumps(measured))\n"
)


def _door_coverage_sources() -> list[str]:
    """The ordered --cov source list the door passes, from the derived helper."""
    flags = action_coverage_flags()
    assert all(_COV_FLAG.match(flag) for flag in flags), flags
    return _COV_FLAG.findall(" ".join(flags))


def _migration_modules() -> tuple[pathlib.Path, ...]:
    return discovered_files(_MIGRATIONS, "00*.py")


def _search_path(roots: list[str], inherited: str) -> str:
    """Join the member roots with the inherited PYTHONPATH, dropping falsy parts.

    An empty segment means the CWD to the interpreter, so a trailing separator
    would let a stale checkout shadow the measured tree.
    """
    return os.pathsep.join(part for part in [*roots, *inherited.split(os.pathsep)] if part)


def _measured_migration_coverage() -> dict[str, list[int]]:
    """Per-file [covered, statements] from a subprocess that applies two schemas.

    The tracer starts before crawlutron is imported, so yoyo's exec_module'd
    migration modules are measured exactly as the battery measures them.
    """
    roots = [str(root) for root in member_src_roots(REPO_ROOT)]
    search_path = _search_path(roots, os.environ.get("PYTHONPATH", ""))
    proc = run_cmd(
        [sys.executable, "-c", _MEASURE_CODE],
        cwd=REPO_ROOT,
        env={
            **os.environ,
            "PYTHONPATH": search_path,
            "CRAWLUTRON_MIGRATIONS_ROOT": str(_MIGRATIONS),
            "CRAWLUTRON_DOOR_COV_SOURCES": json.dumps(_door_coverage_sources()),
        },
        capture=True,
        check=True,
    )
    return json.loads(proc.stdout)


def _ratio(measured: dict[str, list[int]], name: str) -> tuple[int, int]:
    covered, statements = measured[name]
    return covered, statements


def test_the_search_path_never_admits_the_working_directory() -> None:
    """An unset or trailing-separator PYTHONPATH must not leave an empty segment.

    The interpreter reads an empty segment as the CWD, where a stale crawlutron
    checkout could shadow the tree being measured.
    """
    roots = ["/members/core/src", "/members/rest/src"]
    sep = os.pathsep
    cases = {"": roots[-1], "/inherited/src": "/inherited/src", "/inherited/src" + sep: "/inherited/src"}
    for inherited, expected_tail in cases.items():
        joined = _search_path(roots, inherited)
        assert "" not in joined.split(os.pathsep), joined
        assert joined.split(os.pathsep)[:2] == roots, joined
        assert joined.endswith(expected_tail), joined


def test_the_door_coverage_sources_include_the_migrations_path() -> None:
    """Mutant: dropping the migrations flag reds this exact derived source list."""
    sources = _door_coverage_sources()
    assert sources == list(derived_sources()), sources
    migrations = [path.relative_to(REPO_ROOT).as_posix() for path in yoyo_migration_dirs()]
    assert migrations
    assert all(path in sources for path in migrations), sources


def test_every_coverage_consumer_uses_the_same_derived_source_list() -> None:
    """Mutant: a Makefile or action disagreement with the helper reds this row."""
    expected = derived_flags()
    assert action_coverage_flags() == expected
    assert makefile_coverage_flags() == expected


def test_an_executed_migration_reports_its_real_coverage() -> None:
    """A migration the run applied measures above zero, and the rest measure zero."""
    modules = _migration_modules()
    assert modules, "migrations directory emptied: nothing measured"
    assert _TEST_MIGRATIONS.exists(), "tests/test_migrations.py vanished: no longer applies schemas"

    measured = _measured_migration_coverage()
    applied_covered, applied_statements = _ratio(measured, "0001_crawl_jobs_initial.py")
    assert applied_statements > 0, "applied migration has no executable statements"
    assert applied_covered > 0, (
        f"applied migration measured {applied_covered}/{applied_statements}: the tracer cannot see it"
    )

    idle_covered, idle_statements = _ratio(measured, "0001_watches_initial.py")
    assert idle_statements > 0, "unapplied migration has no executable statements"
    assert idle_covered == 0, (
        f"unapplied migration measured {idle_covered}/{idle_statements}: credit without execution"
    )


def test_applied_results_migrations_report_their_real_coverage() -> None:
    """The results migrations the ledger adds execute and measure above zero."""
    measured = _measured_migration_coverage()
    for name in (
        "0001_results_initial.py",
        "0003_results_add_chunks.py",
        "0004_results_retention_totals.py",
    ):
        covered, statements = _ratio(measured, name)
        assert statements > 0, f"{name} has no executable statements"
        assert covered > 0, f"{name} measured {covered}/{statements}: applied but not measured"


def test_partial_coverage_proves_line_level_measurement() -> None:
    """A partly-claimed migration lands strictly between 0 and 100 percent.

    A tracer that merely recorded "this file was touched" would report 100%.
    """
    measured = _measured_migration_coverage()
    covered, statements = _ratio(measured, "0006_crawl_jobs_split_frontier.py")
    assert 0 < covered < statements, (
        f"partly-applied migration measured {covered}/{statements}: not line-level coverage"
    )
