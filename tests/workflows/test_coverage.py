"""The census proves uniformity: every workflow and job is governed."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from tests.workflows._census import (
    WAIVER_CEILINGS,
    legacy_ci_tests_remaining,
    missing_decisions,
    waiver_counts,
)
from tests.workflows._model import JOBS, WORKFLOWS
from tests.workflows._registry import CATALOG, Decision, decision


def test_every_workflow_on_disk_has_a_named_decision() -> None:
    assert WORKFLOWS and CATALOG, "the census cannot be satisfied by an empty surface"
    assert not missing_decisions(), f"workflows with no decision: {sorted(missing_decisions())}"
    assert set(CATALOG) == {item.stem for item in WORKFLOWS}


def test_a_workflow_with_no_decision_is_detected() -> None:
    assert missing_decisions(stems=("ghost-workflow",)) == {"ghost-workflow"}


def test_a_ghost_job_name_cannot_be_registered() -> None:
    with pytest.raises(ValueError, match="unknown job"):
        decision("weekly", Decision.MUTATION_BOUNDED, jobs=("ghost-job",))


def test_decision_ids_are_distinct_within_a_workflow() -> None:
    for stem, entries in CATALOG.items():
        ids = [kind for kind, _ in entries]
        assert len(ids) == len(set(ids)), f"{stem} registers a decision twice"


def test_every_job_either_runs_steps_or_calls_a_workflow() -> None:
    assert all(bool(job.steps) or bool(job.uses) for job in JOBS)


def test_waiver_tables_match_their_ceilings() -> None:
    counts = waiver_counts()
    assert counts == WAIVER_CEILINGS


def test_a_mistyped_workflow_or_decision_cannot_be_registered() -> None:
    with pytest.raises(ValidationError, match="unknown workflow"):
        decision("xcfb", Decision.FULL_MARKER_SET)
    typo = "XCFB"
    with pytest.raises(AttributeError):
        getattr(Decision, typo)
    assert len(Decision.__members__) == len({item.value for item in Decision})


def test_no_legacy_ci_tests_remain() -> None:
    """Every legacy top-level CI text-contract test must be retired by typed migration."""
    remaining = legacy_ci_tests_remaining()
    assert not remaining, f"legacy CI tests must be deleted; still present: {sorted(remaining)}"


def test_legacy_ci_tests_census_detects_a_ghost(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Bite: a stray tests/test_ci_ghost.py must be named by the census."""
    ghost = tmp_path / "test_ci_ghost.py"
    ghost.write_text("def test_ghost() -> None: ...\n", encoding="utf-8")
    monkeypatch.setattr("tests.workflows._census.TESTS_DIR", tmp_path)
    assert legacy_ci_tests_remaining() == {"test_ci_ghost.py"}
    monkeypatch.setattr("tests.workflows._census.TESTS_DIR", tmp_path)
    assert legacy_ci_tests_remaining() == {"test_ci_ghost.py"}
