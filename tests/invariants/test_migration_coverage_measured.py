"""Migrations are measured line by line: executed lines count, the rest do not.

Coverage can only see yoyo's migrations because `[tool.coverage.run].source` carries
the derived migrations dir; yoyo names each module after its absolute path.
"""

from __future__ import annotations

import json
import os
import pathlib
import sys

from tests._subprocess_helpers import run_cmd
from tests._walk_primitives import discovered_files, member_src_roots
from tests.chokepoint_paths import REPO_ROOT

_MIGRATIONS = REPO_ROOT / "packages/core/src/crawlutron/storage/migrations"
_TEST_MIGRATIONS = REPO_ROOT / "tests/test_migrations.py"

_MEASURE_CODE = (
    "import coverage, json, os, tempfile\n"
    "from pathlib import Path\n"
    'cov = coverage.Coverage(config_file=True, data_file=tempfile.mktemp(suffix=".cov", dir="/tmp"))\n'
    "cov.start()\n"
    "from crawlutron.storage.migrations.runner import migrate_store\n"
    "from crawlutron.storage.migrations.manifest import StoreSchema\n"
    'migrate_store(tempfile.mktemp(suffix=".db"), StoreSchema.CRAWL_JOBS)\n'
    "cov.stop()\n"
    'root = Path(os.environ["CRAWLUTRON_MIGRATIONS_ROOT"]).resolve()\n'
    "measured = {}\n"
    'for m in sorted(root.glob("00*.py")):\n'
    "    _, statements, excluded, missing, _ = cov.analysis2(str(m))\n"
    "    executable = [s for s in statements if s not in excluded]\n"
    "    measured[m.name] = [len(executable) - len(missing), len(executable)]\n"
    "print(json.dumps(measured))\n"
)


def _migration_modules() -> tuple[pathlib.Path, ...]:
    return discovered_files(_MIGRATIONS, "00*.py")


def _measured_migration_coverage() -> dict[str, list[int]]:
    """Per-file [covered, statements] from a subprocess that applies one schema.

    The tracer starts before crawlutron is imported, so yoyo's exec_module'd
    migration modules are measured exactly as the battery measures them.
    """
    roots = [str(root) for root in member_src_roots(REPO_ROOT)]
    search_path = os.pathsep.join([*roots, os.environ.get("PYTHONPATH", "")])
    proc = run_cmd(
        [sys.executable, "-c", _MEASURE_CODE],
        cwd=REPO_ROOT,
        env={**os.environ, "PYTHONPATH": search_path, "CRAWLUTRON_MIGRATIONS_ROOT": str(_MIGRATIONS)},
        capture=True,
        check=True,
    )
    return json.loads(proc.stdout)


def _ratio(measured: dict[str, list[int]], name: str) -> tuple[int, int]:
    covered, statements = measured[name]
    return covered, statements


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

    idle_covered, idle_statements = _ratio(measured, "0001_results_initial.py")
    assert idle_statements > 0, "unapplied migration has no executable statements"
    assert idle_covered == 0, (
        f"unapplied migration measured {idle_covered}/{idle_statements}: credit without execution"
    )


def test_partial_coverage_proves_line_level_measurement() -> None:
    """A partly-claimed migration lands strictly between 0 and 100 percent.

    A tracer that merely recorded "this file was touched" would report 100%.
    """
    measured = _measured_migration_coverage()
    covered, statements = _ratio(measured, "0006_crawl_jobs_split_frontier.py")
    assert 0 < covered < statements, (
        f"partly-applied migration measured {covered}/{statements}: not line-level coverage"
    )
