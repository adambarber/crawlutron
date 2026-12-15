"""Report every test's own verdict as JSON, so a replay compares two runs instead of reading a screen.

Loaded with ``-p`` beside the run; the destination arrives in ``VERSION_REPLAY_REPORT``, never in
argv. Module-level state, because a class in ``scripts/`` is sealed out by the metrics budget.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

DESTINATION_ENV = "VERSION_REPLAY_REPORT"
REPORT_MODULE = "scripts.release._replay_report"

#: One run's verdict per node id, plus every module that failed to collect.
VERDICTS: dict[str, str] = {}
ERRORS: list[str] = []


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    """Keep the worst verdict a test reached: a setup or teardown failure outranks a passed call."""
    if report.when == "call" and report.outcome == "passed":
        VERDICTS[report.nodeid] = "passed"
    elif report.outcome == "failed":
        VERDICTS[report.nodeid] = "failed"
    elif report.outcome == "skipped":
        VERDICTS.setdefault(report.nodeid, "skipped")


def pytest_collectreport(report: pytest.CollectReport) -> None:
    """A collector that failed is a tree that will not build, never a test's verdict."""
    if report.failed:
        ERRORS.append(report.nodeid)


def pytest_sessionfinish() -> None:
    """Write the whole run's verdicts once, so a half-finished run leaves no readable report."""
    Path(os.environ[DESTINATION_ENV]).write_text(
        json.dumps({"verdicts": VERDICTS, "errors": ERRORS}), encoding="utf-8"
    )
