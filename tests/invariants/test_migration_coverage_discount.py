"""Migrations measure 0%: yoyo loads them outside the tracer (#1715).

Reds if coverage becomes nonzero, the dir empties, or schemas stop being applied.
"""

from __future__ import annotations

import json
import pathlib
import sys

from tests._subprocess_helpers import run_cmd
from tests._walk_primitives import discovered_files
from tests.chokepoint_paths import REPO_ROOT

_MIGRATIONS = REPO_ROOT / "packages/core/src/crawlutron/storage/migrations"
_TEST_MIGRATIONS = REPO_ROOT / "tests/test_migrations.py"

_MEASURE_CODE = (
    "import coverage, json, tempfile\n"
    "from pathlib import Path\n"
    'cov = coverage.Coverage(config_file=True, data_file=tempfile.mktemp(suffix=".cov", dir="/tmp"))\n'
    "cov.start()\n"
    "from crawlutron.storage.migrations.runner import migrate_store\n"
    "from crawlutron.storage.migrations.manifest import StoreSchema\n"
    'migrate_store(tempfile.mktemp(suffix=".db"), StoreSchema.CRAWL_JOBS)\n'
    "cov.stop()\n"
    'root = Path("packages/core/src/crawlutron/storage/migrations").resolve()\n'
    "total_exec = total_missing = 0\n"
    'for m in sorted(root.glob("00*.py")):\n'
    '    if m.name == "__init__.py":\n'
    "        continue\n"
    "    _, statements, excluded, missing, _ = cov.analysis2(str(m))\n"
    "    exec_lines = [s for s in statements if s not in excluded]\n"
    "    total_exec += len(exec_lines)\n"
    "    total_missing += len(missing)\n"
    'print(json.dumps({"exec": total_exec, "missing": total_missing}))\n'
)


def _migration_modules() -> tuple[pathlib.Path, ...]:
    return discovered_files(_MIGRATIONS, "00*.py")


def _measured_migration_coverage() -> dict[str, int]:
    """Run migrations in a subprocess under the battery's coverage config so the
    tracer is active before crawlutron is imported; yoyo's exec_module'd modules
    are then measured exactly as the battery measures them (0% covered)."""
    proc = run_cmd(
        [sys.executable, "-c", _MEASURE_CODE],
        cwd=REPO_ROOT,
        capture=True,
        check=True,
    )
    return json.loads(proc.stdout)


def test_migrations_discount_measured_zero() -> None:
    """Measured migration coverage is 0%; the discount is load-bearing."""
    modules = _migration_modules()
    assert modules, "migrations directory emptied: discount subject vanished"
    assert _TEST_MIGRATIONS.exists(), "tests/test_migrations.py vanished: no longer applies schemas"

    measured = _measured_migration_coverage()
    total_exec = measured["exec"]
    total_missing = measured["missing"]

    assert total_exec > 0, "no executable migration statements: nothing to discount"
    assert total_missing == total_exec, (
        f"migration coverage is {total_exec - total_missing}/{total_exec}, not 0: discount no longer valid"
    )
